#!/usr/bin/env python3
"""Validate, create, update, transition, list, show and lint swarm tasks.

Commands
--------
check       --file TASK_JSON
create      --file TASK_JSON [--dedup-mode strict|warn|off] [--ready] [--force]
update      --task T --file PATCH_JSON --expect-version N
transition  --task T --to STATUS --reason TEXT [--approve] [--approved-by AGENT]
list        [--status S] [--type T] [--assignee A] [--ready-only]
show        --task T
lint        [--strict]
"""

from __future__ import annotations

import copy
import json
import pathlib
import re
import sys

import swarmlib as lib

MUTABLE_FIELDS = [
    "title", "objective", "inputs", "outputs", "dependencies",
    "acceptance_criteria", "required_capabilities", "priority",
    "estimated_cost", "risk_level", "type", "parent_task_id", "deadline",
    "benefit", "tags", "notes", "retry",
]

MANUAL_TRANSITIONS = {
    "proposed": {"ready", "needs_approval", "cancelled", "superseded"},
    "needs_approval": {"ready", "cancelled"},
    "ready": {"blocked", "cancelled", "superseded"},
    "claimed": {"blocked", "failed", "cancelled"},
    "in_progress": {"review", "blocked", "failed", "cancelled", "needs_approval"},
    "review": {"in_progress", "failed"},
    "blocked": {"ready", "failed", "cancelled"},
    "failed": {"ready", "proposed", "cancelled"},
    # v1.10: ``dropped`` is set only by the holder (claim_task.py drop); any
    # peer who disagrees reopens it with --to ready, and it can still be
    # cancelled/superseded like other terminal statuses.
    "dropped": {"ready", "cancelled", "superseded"},
    "completed": set(),
    "cancelled": set(),
    "superseded": set(),
}

DEFAULT_RETRY = {"count": 0, "max": 3}
TERMINAL = lib.TERMINAL_TASK_STATUSES
CLAIM_NULL = lib.CLAIM_NULL_STATUSES
# v1.5 gate claims (review F2-D): a ``needs_approval`` task is claimable so that
# exactly one agent owns the pending user question, and claim_task.py keeps the
# status at ``needs_approval`` on purpose. That combination is therefore legal —
# it is not part of the lint's "claim must be null" set, and a live claim file is
# expected while the gate is claimed. Every other CLAIM_NULL status still must
# have ``claim = null``.
GATE_CLAIM_STATUSES = {"needs_approval"}
CLAIM_NULL_LINT = CLAIM_NULL - GATE_CLAIM_STATUSES
CLAIM_LIVE_STATUSES = set(lib.CLAIM_BEARING_STATUSES) | GATE_CLAIM_STATUSES
_RISK_RANK = {"low": 0, "medium": 1, "high": 2}

# Acceptance criteria must describe an outcome, not a promise. These are the
# placeholder forms that used to slip through and make "completed" forgeable
# (audit P0-1); the list mirrors validate_delivery.py's evidence gate.
_CRITERIA_PLACEHOLDERS = (
    "tbd", "tba", "todo", "pending", "n/a", "na", "none", "null", "nil",
    "-", "--", "…", "...", "?", "done", "ok", "good", "fine", "works",
    "无", "暂无", "待补", "待定", "未验证", "待验证", "应该可以",
)


def _is_placeholder_criterion(text):
    norm = " ".join(str(text or "").strip().lower().split())
    return norm in _CRITERIA_PLACEHOLDERS


def _semantic_error_code(errors):
    """Map the first cycle/dependency problem to its stable error code."""
    joined = "\n".join(errors)
    for code in ("DEP_CYCLE", "DEP_UNSATISFIED"):
        if "(%s)" % code in joined:
            return code
    return "SEMANTIC_INVALID"


# --------------------------------------------------------------------------- #
# v1.5 atomicity: a task is one independently claimable work package
#
# Review F12: swarmlib's shared marker list treated "同时" as a chain (false
# positives on legitimate one-step Chinese tasks) while missing numbered steps,
# "then"/"之后" and the no-space "a;b" form. The canonical helper is shared with
# other CLIs, so this module refines the title/objective chain rule locally and
# keeps swarmlib's structural limits.
# --------------------------------------------------------------------------- #
_CHAIN_CN_MARKERS = ("然后", "接着", "并且", "以及", "之后", "再发布")
_CHAIN_THEN_RE = re.compile(r"\bthen\s+([A-Za-z][A-Za-z'-]*)", re.IGNORECASE)
_CHAIN_STEP_RE = re.compile(
    r"(?:^|[\s，。；;])(?:\(\s*[0-9]{1,2}\s*\)"
    r"|第\s*[一二三四五六七八九十百0-9]+\s*步"
    r"|步骤\s*[0-9]+|[0-9]{1,2}\s*[.)、]\s+)")
_CHAIN_SEMICOLON_RE = re.compile(r"[;；]")


def _then_chain(text):
    """True when "then" introduces another action (not a state pair).

    "Blocked then unblocked" describes one state transition, while "render then
    publish" is two steps: the word after "then" must be an actionable form.
    """
    for match in _CHAIN_THEN_RE.finditer(text):
        word = match.group(1).lower()
        if word.endswith(("ed", "ing")):
            continue
        return True
    return False


def _chain_problems(task):
    """Review F12: one consistent chain detector for every wording form."""
    text = "%s\n%s" % (task.get("title") or "", task.get("objective") or "")
    lowered = text.lower()
    for marker in _CHAIN_CN_MARKERS:
        if marker in text:
            return ["title/objective chains multiple steps (%r); split it into "
                    "independent tasks" % marker]
    if _then_chain(lowered):
        return ["title/objective chains multiple steps ('then'); split it into "
                "independent tasks"]
    if _CHAIN_STEP_RE.search(text):
        return ["title/objective contains numbered steps; split it into "
                "independent tasks"]
    if _CHAIN_SEMICOLON_RE.search(text):
        return ["title/objective chains multiple steps (';'); split it into "
                "independent tasks"]
    return []


def task_atomicity_problems(task):
    """Atomicity gate: swarmlib structural limits + the refined chain wording."""
    problems = [problem for problem in lib.task_atomicity_problems(task)
                if not problem.startswith(
                    "title/objective chains multiple steps")]
    problems.extend(_chain_problems(task))
    return problems


# --------------------------------------------------------------------------- #
# Draft normalization and semantic validation
# --------------------------------------------------------------------------- #

def _load_object(path, label):
    doc = lib.read_json(path)
    if not isinstance(doc, dict):
        raise lib.SwarmError("SCHEMA_INVALID",
                             "%s must contain a JSON object: %s" % (label, path),
                             lib.EXIT_USAGE, {"path": str(path)})
    return doc


def _normalize_capabilities(value):
    if value is None:
        return []
    if not isinstance(value, list):
        raise lib.SwarmError("SEMANTIC_INVALID",
                             "required_capabilities must be an array",
                             lib.EXIT_USAGE)
    bad = [item for item in value if item not in lib.CAPABILITIES]
    if bad:
        raise lib.SwarmError(
            "SEMANTIC_INVALID",
            "invalid required_capabilities %s (allowed: %s)"
            % (", ".join(map(str, bad)), ", ".join(lib.CAPABILITIES)),
            lib.EXIT_USAGE, {"capabilities": bad})
    return value


def _normalize_task_draft(draft, project_id, agent_id):
    """Overwrite generated/derived fields, fill optional defaults (amendments)."""
    task = copy.deepcopy(draft)
    task["task_id"] = "T-000"  # placeholder; real id is allocated under lock
    task["project_id"] = project_id
    task["created_by"] = agent_id
    task["created_at"] = lib.ts_str()
    task["updated_at"] = task["created_at"]
    task["version"] = 1
    task["claim"] = None
    task["result"] = None
    task.setdefault("parent_task_id", None)
    task.setdefault("deadline", None)
    task.setdefault("benefit", 50)
    task.setdefault("discovery_reason", None)
    task.setdefault("dedup", None)
    task.setdefault("supersedes", None)
    task.setdefault("notes", "")
    task.setdefault("tags", [])
    if task.get("retry") is None:
        task["retry"] = dict(DEFAULT_RETRY)
    if task.get("required_capabilities") is None:
        task["required_capabilities"] = []
    _normalize_capabilities(task.get("required_capabilities"))
    if task.get("risk_level") == "high":
        approval = task.get("approval")
        if approval is None:
            task["approval"] = {"required": True, "approved_by": None,
                                "approved_at": None, "note": None}
        elif not isinstance(approval, dict) or approval.get("required") is not True:
            raise lib.SwarmError(
                "SEMANTIC_INVALID",
                "risk_level 'high' requires approval.required = true",
                lib.EXIT_USAGE)
        elif approval.get("approved_by") or approval.get("approved_at"):
            # F9: an approval is a recorded user decision. A task draft that
            # asserts approved_by would let the author self-approve the gate, so
            # it is rejected: record the decision with approval.py answer (or the
            # legacy transition --approve path) instead.
            raise lib.SwarmError(
                "PERMISSION_DENIED",
                "a task draft cannot assert approval.approved_by; record the "
                "user decision with approval.py answer --task ... --by user:<id>",
                lib.EXIT_POLICY,
                {"approved_by": approval.get("approved_by"),
                 "approved_at": approval.get("approved_at")})
    else:
        task.setdefault("approval", None)
    # status is derived later; a draft value is ignored.
    task.pop("status", None)
    return task


def _tasks_map(pdir):
    return lib.read_profile_tasks(lib.all_tasks(pdir))


def _dependency_graph(tasks_by_id, candidate=None):
    graph = {}
    for task_id, task in tasks_by_id.items():
        graph[task_id] = list(task.get("dependencies") or [])
    if candidate is not None:
        graph[candidate["task_id"]] = list(candidate.get("dependencies") or [])
    return graph


def _semantic_errors(task, tasks_by_id, project, self_id=None):
    errors = []
    task_id = self_id or task.get("task_id")
    # acceptance criteria must be concrete: "TBD" cannot be delivered or
    # verified, so it must not be allowed to define done (audit P0-1).
    for criterion in task.get("acceptance_criteria") or []:
        if _is_placeholder_criterion(criterion):
            errors.append(
                "acceptance_criteria: placeholder %r cannot define done; "
                "state a verifiable outcome" % (criterion,))
    # capabilities
    for capability in task.get("required_capabilities") or []:
        if capability not in lib.CAPABILITIES:
            errors.append("required_capabilities: %r is not a capability" % capability)
    # dependencies
    deps = task.get("dependencies") or []
    for dep in deps:
        if not isinstance(dep, str) or not lib.DEP_ID_RE.match(dep):
            errors.append("dependencies: invalid task id %r" % (dep,))
            continue
        if dep == task_id:
            errors.append("dependencies: task cannot depend on itself (%s)" % dep)
        if dep not in tasks_by_id:
            errors.append("dependencies: %s does not exist (DEP_UNSATISFIED)" % dep)
    graph = _dependency_graph(tasks_by_id)
    graph[task_id] = list(deps)
    cycles = lib.find_dependency_cycles(graph)
    for cycle in cycles:
        errors.append("dependencies: cycle %s (DEP_CYCLE)"
                      % " -> ".join(cycle))
    # parent task chain
    parent = task.get("parent_task_id")
    if parent is not None:
        if not isinstance(parent, str) or not lib.DEP_ID_RE.match(parent):
            errors.append("parent_task_id: invalid task id %r" % (parent,))
        elif parent not in tasks_by_id:
            errors.append("parent_task_id: %s does not exist" % parent)
    # retry bounds
    retry = task.get("retry")
    if retry is not None:
        if not isinstance(retry, dict):
            errors.append("retry: must be an object")
        else:
            count = retry.get("count")
            maximum = retry.get("max")
            if not isinstance(count, int) or isinstance(count, bool) or count < 0:
                errors.append("retry.count: must be an integer >= 0")
            if not isinstance(maximum, int) or isinstance(maximum, bool) or maximum < 1:
                errors.append("retry.max: must be an integer >= 1")
            if isinstance(count, int) and isinstance(maximum, int) and count > maximum:
                errors.append("retry: count %d exceeds max %d" % (count, maximum))
    # risk / approval
    policy = project.get("policy") or {}
    if task.get("risk_level") == "high":
        approval = task.get("approval")
        if not isinstance(approval, dict) or approval.get("required") is not True:
            errors.append("approval: risk_level high requires approval.required = true")
    # status/claim invariant for unclaimed statuses (drafts are unclaimed)
    if task.get("claim") is not None and task.get("status") in CLAIM_NULL_LINT:
        errors.append("claim: status %r must have claim = null"
                      % task.get("status"))
    return errors


def _derive_status(task, ready_requested, tasks_by_id, project):
    policy = project.get("policy") or {}
    if (task.get("risk_level") == "high"
            and policy.get("require_verification", True)):
        return "needs_approval"
    if ready_requested:
        ok, _problems = lib.task_deps_satisfied(None, task, tasks_by_id)
        if ok:
            return "ready"
    return "proposed"


def _normalized_set(items):
    return {lib.normalize_text(item) for item in (items or [])}


def _dedup_fallback_relation(candidate, new_task):
    """lib.dedup_relation minus the self-wording exemption (review F7)."""
    same_outputs = (_normalized_set(candidate.get("outputs"))
                    == _normalized_set(new_task.get("outputs")))
    if same_outputs and candidate.get("outputs"):
        return "duplicate_of"
    if lib.normalize_text(candidate.get("objective") or "") == lib.normalize_text(
            new_task.get("objective") or ""):
        return "partial_overlap"
    return "related"


def _dedup_relation(candidate, new_task):
    """Review F7: ``independent_verification`` is a task *role*, not a wording.

    The old rule let a copy of a task escape strict dedup just by putting
    "verify"/"复核" in its own title or objective. The exemption now requires an
    actual verification task (``type == "verification"``) that is anchored to the
    candidate (depends on it or produces one of its outputs).
    """
    relation = lib.dedup_relation(candidate, new_task)
    if relation != "independent_verification":
        return relation
    if str(new_task.get("type") or "") != "verification":
        return _dedup_fallback_relation(candidate, new_task)
    if candidate.get("task_id") in set(new_task.get("dependencies") or []):
        return relation
    candidate_outputs = {lib.normalize_text(item)
                         for item in candidate.get("outputs") or []}
    outputs = {lib.normalize_text(item)
               for item in new_task.get("outputs") or []}
    if candidate_outputs and (outputs & candidate_outputs):
        return relation
    return _dedup_fallback_relation(candidate, new_task)


def _dedup_candidates(pdir, candidate, threshold):
    matches = []
    for other in lib.all_tasks(pdir):
        if other.get("status") in TERMINAL:
            continue
        similarity = lib.task_similarity(other, candidate)
        if similarity >= threshold:
            matches.append((similarity, other))
    matches.sort(key=lambda pair: pair[0], reverse=True)
    if not matches:
        return None
    best_similarity, best_task = matches[0]
    relation = _dedup_relation(best_task, candidate)
    return {
        "relation": relation,
        "related_tasks": [item[1]["task_id"] for item in matches],
        "similarity": round(min(1.0, best_similarity), 6),
        "checked_at": lib.ts_str(),
        "_best": best_task,
        "_matches": [{"task_id": item[1]["task_id"],
                      "title": item[1].get("title"),
                      "similarity": round(item[0], 6)} for item in matches],
    }


def _parent_depth(task, tasks_by_id):
    depth = 0
    seen = set()
    current = task
    while current is not None:
        parent = current.get("parent_task_id")
        if not parent:
            return depth
        if parent in seen:
            return depth
        seen.add(parent)
        depth += 1
        current = tasks_by_id.get(parent)
    return depth


def _recent_session_task_count(pdir, agent_id, session_id, hours=24):
    now = lib.now_utc()
    count = 0
    for event in lib.iter_events(pdir):
        if event.get("type") != "task.created":
            continue
        if event.get("agent_id") != agent_id:
            continue
        if session_id and event.get("session_id") not in ("", session_id):
            continue
        try:
            age = (now - lib.parse_ts(event.get("ts"))).total_seconds()
        except ValueError:
            continue
        if age <= hours * 3600:
            count += 1
    return count


def _budget_check(pdir, project, tasks, config, task, agent_id, session_id):
    problems = []
    warnings = []
    try:
        max_open = int(lib.config_get(config, "defaults.max_open_tasks", 60))
    except (TypeError, ValueError):
        max_open = 60
    max_total = int(lib.config_get(config, "budget.max_total_tasks", 500))
    try:
        max_depth = int(lib.config_get(config, "defaults.max_task_depth", 4))
    except (TypeError, ValueError):
        max_depth = 4
    try:
        max_session = int(lib.config_get(config,
                                         "defaults.max_tasks_per_agent_session", 12))
    except (TypeError, ValueError):
        max_session = 12
    open_count = sum(1 for item in tasks
                     if item.get("status") not in TERMINAL)
    if open_count >= max_open:
        problems.append({"reason": "max_open_tasks", "limit": max_open,
                         "value": open_count})
    if len(tasks) >= max_total:
        problems.append({"reason": "max_total_tasks", "limit": max_total,
                         "value": len(tasks)})
    by_id = lib.read_profile_tasks(tasks)
    depth = _parent_depth(task, by_id)
    if depth > max_depth:
        problems.append({"reason": "max_task_depth", "limit": max_depth,
                         "value": depth})
    recent = _recent_session_task_count(pdir, agent_id, session_id)
    if recent >= max_session:
        warnings.append({"reason": "max_tasks_per_agent_session",
                         "limit": max_session, "value": recent})
    return problems, warnings


# --------------------------------------------------------------------------- #
# check / create
# --------------------------------------------------------------------------- #

def cmd_check(args, ctx):
    agent = ctx.agent_id or "A-other-check"
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    draft = _load_object(args.file, "task draft")
    task = _normalize_task_draft(draft, project["project_id"], agent)
    tasks_by_id = _tasks_map(pdir)
    task["status"] = _derive_status(task, False, tasks_by_id, project)
    errors = []
    errors.extend(lib.validate_doc("task", task))
    errors.extend(_semantic_errors(task, tasks_by_id, project))
    data = {
        "valid": not errors,
        "errors": errors,
        "warnings": [],
        "normalized": task,
    }
    if errors:
        raise lib.SwarmError(_semantic_error_code(errors) if not any(
            "missing required" in item or "expected" in item for item in errors)
            else "SCHEMA_INVALID",
            "task draft is invalid: %s" % "; ".join(errors[:5]),
            lib.EXIT_USAGE, {"errors": errors, "normalized": task})
    lines = ["task draft is valid (%d acceptance criteria)"
             % len(task.get("acceptance_criteria") or [])]
    return lib.Result("validate_task.check", project["project_id"], data, lines)


def cmd_create(args, ctx):
    agent = ctx.require_agent()
    project = ctx.load_project_doc()
    lib.require_not_aborted(project, "task create")
    pdir = ctx.pdir()
    # v1.2: completed projects are read-only for task mutations.
    lib.ensure_project_writable(project, pdir, "task create")
    # A19: final/expired refuse new tasks (exit 5 BUDGET_EXHAUSTED); the
    # delivery tier refuses by default (exit 5 PHASE_RESTRICTED) and can be
    # bypassed explicitly with --allow-delivery-task. No deadline -> no change.
    lib.require_deadline_allows_create(
        project,
        allow_delivery=bool(getattr(args, "allow_delivery_task", False)))
    config = ctx.config
    draft = _load_object(args.file, "task draft")
    task = _normalize_task_draft(draft, project["project_id"], agent)
    tasks_by_id = _tasks_map(pdir)
    ready_requested = bool(getattr(args, "ready", False))
    warnings = []
    task["status"] = _derive_status(task, ready_requested, tasks_by_id, project)
    if ready_requested and task["status"] == "proposed":
        warnings.append("--ready requested but dependencies are not all "
                        "completed; created as proposed")
    errors = []
    errors.extend(lib.validate_doc("task", task))
    errors.extend(_semantic_errors(task, tasks_by_id, project))
    if errors:
        raise lib.SwarmError(
            _semantic_error_code(errors) if not any(
                "missing required" in item or "expected" in item for item in errors)
            else "SCHEMA_INVALID",
            "task is invalid: %s" % "; ".join(errors[:5]),
            lib.EXIT_USAGE, {"errors": errors})

    # v1.5: a published task must be one atomic, independently claimable unit.
    atomicity = task_atomicity_problems(task)
    non_atomic_override = None
    if atomicity:
        if not getattr(args, "allow_non_atomic", False):
            raise lib.SwarmError(
                "NON_ATOMIC_TASK",
                "task is not atomic: %s (split it into child tasks, or pass "
                "--allow-non-atomic --reason ...)" % "; ".join(atomicity[:3]),
                lib.EXIT_USAGE,
                {"problems": atomicity,
                 "hint": "validate_task.py split --task <parent> --file children.json"})
        non_atomic_override = (getattr(args, "reason", None) or "").strip()
        if not non_atomic_override:
            raise lib.SwarmError(
                "USAGE",
                "--reason is required when --allow-non-atomic is used",
                lib.EXIT_USAGE)
        task["notes"] = ((task.get("notes") or "").rstrip()
                         + "\nnon-atomic override: " + non_atomic_override).strip()

    dedup_mode = getattr(args, "dedup_mode", None) or "strict"
    threshold = float(lib.config_get(config,
                                     "defaults.dedup_similarity_threshold", 0.6))
    dedup_record = None
    problems = []
    forced = False
    final = None

    def build(task_id):
        doc = copy.deepcopy(final)
        doc["task_id"] = task_id
        errors = lib.validate_doc("task", doc)
        if errors:
            raise lib.SwarmError(
                "SCHEMA_INVALID",
                "generated task is invalid: %s" % "; ".join(errors[:5]),
                lib.EXIT_USAGE, {"errors": errors})
        return doc

    with lib.lock(pdir, "project", timeout=lib.lock_timeout_of(config),
                  stale_seconds=lib.stale_lock_of(config)):
        # F-03: the writability/deadline pre-checks above run before the lock.
        # Re-read PROJECT.json once the lock is held so `update --status
        # completed|archived` (which writes under this same lock) cannot commit
        # between the pre-check and the task write.
        fresh_project = lib.read_json(lib.project_json_path(pdir))
        lib.ensure_project_writable(fresh_project, pdir, "task create")
        lib.require_deadline_allows_create(
            fresh_project,
            allow_delivery=bool(getattr(args, "allow_delivery_task", False)))
        # F7: dedup and the budget gate used to be checked before this lock, so
        # two concurrent creates could both pass strict dedup (and the open-task
        # budget) and publish duplicates. Re-check both inside the lock.
        tasks_now = lib.all_tasks(pdir)
        if dedup_mode != "off":
            candidate_info = _dedup_candidates(pdir, task, threshold)
            if candidate_info is not None:
                relation = candidate_info["relation"]
                dedup_record = {
                    "relation": relation,
                    "related_tasks": candidate_info["related_tasks"],
                    "similarity": candidate_info["similarity"],
                    "checked_at": candidate_info["checked_at"],
                }
                task["dedup"] = dedup_record
                if (relation != "independent_verification"
                        and dedup_mode == "strict"):
                    raise lib.SwarmError(
                        "DUPLICATE_TASK",
                        "%s: %s duplicate of %s (similarity %.3f)"
                        % (relation, task.get("title"),
                           candidate_info["_best"]["task_id"],
                           candidate_info["similarity"]),
                        lib.EXIT_CONFLICT,
                        {"relation": relation,
                         "candidates": candidate_info["_matches"]})
                warnings.append(
                    "dedup: %s with %s (similarity %.3f)"
                    % (relation, candidate_info["_matches"][0]["task_id"],
                       candidate_info["similarity"]))
        problems, budget_warnings = _budget_check(
            pdir, fresh_project, tasks_now, config, task, agent,
            ctx.session_id)
        warnings.extend("budget: %s=%s >= %s" % (item["reason"], item["value"],
                                                 item["limit"])
                        for item in budget_warnings)
        if problems:
            if not getattr(args, "force", False):
                raise lib.SwarmError(
                    "BUDGET_EXCEEDED",
                    "task creation would exceed budget: %s"
                    % ", ".join("%s=%s>=%s" % (item["reason"], item["value"],
                                               item["limit"])
                                for item in problems),
                    lib.EXIT_POLICY,
                    {"problems": problems, "warnings": warnings})
            forced = True
            warnings.append("budget gate bypassed with --force")
        final = dict(task)
        final["dedup"] = dedup_record
        final["status"] = task["status"]
        # A17.3: the first task of an empty project belongs to the planner.
        if len(tasks_now) == 0:
            lib.check_planning_lease(pdir, agent)
        written = lib.allocate_numbered(pdir, "task", build)
    # A17.3: the planner's first task completes planning; release its lease.
    lib.release_plan_lease(pdir, agent, config)

    details = {
        "title": written.get("title"),
        "type": written.get("type"),
        "status": written.get("status"),
    }
    if dedup_record is not None:
        details["dedup"] = dedup_record
    if forced:
        details["forced"] = True
    if non_atomic_override is not None:
        details["non_atomic_override"] = non_atomic_override
        details["atomicity_problems"] = atomicity
    lib.emit_event(pdir, project["project_id"], agent, ctx.client, ctx.session_id,
                   "task.created",
                   "created %s: %s" % (written["task_id"], written.get("title")),
                   task_id=written["task_id"], details=details, config=config)
    if problems:
        lib.emit_event(pdir, project["project_id"], agent, ctx.client,
                       ctx.session_id, "budget.warning",
                       "budget gate bypassed for %s (%s)"
                       % (written["task_id"],
                          ", ".join(item["reason"] for item in problems)),
                       task_id=written["task_id"],
                       details={"problems": problems, "forced": True},
                       config=config)
    data = {
        "task": written,
        "dedup": dedup_record,
        "warnings": warnings,
        "forced": forced,
        "atomicity": atomicity,
        "non_atomic_override": non_atomic_override,
    }
    lines = ["created %s [%s/%s] %s"
             % (written["task_id"], written.get("type"), written.get("status"),
                written.get("title"))]
    lines.extend("warning: %s" % item for item in warnings)
    return lib.Result("validate_task.create", project["project_id"], data, lines)


# --------------------------------------------------------------------------- #
# update / transition
# --------------------------------------------------------------------------- #

def cmd_update(args, ctx):
    agent = ctx.require_agent()
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    # v1.2: completed projects are read-only for task mutations.
    lib.ensure_project_writable(project, pdir, "task update")
    config = ctx.config
    patch = _load_object(args.file, "task patch")
    unknown = sorted(key for key in patch if key not in MUTABLE_FIELDS)
    if unknown:
        raise lib.SwarmError(
            "SEMANTIC_INVALID",
            "fields not mutable through update: %s (allowed: %s)"
            % (", ".join(unknown), ", ".join(MUTABLE_FIELDS)),
            lib.EXIT_USAGE, {"unknown": unknown})
    if not patch:
        raise lib.SwarmError("USAGE", "patch file is empty", lib.EXIT_USAGE)
    expect = int(args.expect_version)
    with lib.lock(pdir, "task-{}".format(args.task),
                  timeout=lib.lock_timeout_of(config),
                  stale_seconds=lib.stale_lock_of(config)):
        current = lib.read_task(pdir, args.task)
        if current.get("version") != expect:
            raise lib.SwarmError(
                "VERSION_CONFLICT",
                "version conflict on %s: expected %s, found %s"
                % (args.task, expect, current.get("version")),
                lib.EXIT_CONFLICT,
                {"task_id": args.task, "expected": expect,
                 "actual": current.get("version")})
        # F6: update must not be used to dissolve the high-risk approval gate.
        # Lowering risk_level would let a needs_approval task be moved to ready
        # without any human approval, so the downgrade is refused for any
        # non-terminal task (cancel/supersede the task instead).
        if ("risk_level" in patch
                and patch.get("risk_level") != current.get("risk_level")
                and current.get("status") not in TERMINAL):
            old_rank = _RISK_RANK.get(current.get("risk_level"), 0)
            new_rank = _RISK_RANK.get(patch.get("risk_level"), 0)
            if new_rank < old_rank:
                raise lib.SwarmError(
                    "RISK_DOWNGRADE_FORBIDDEN",
                    "cannot lower %s risk_level %r -> %r through update: a "
                    "high-risk task must be approved or cancelled/superseded, "
                    "never downgraded around the approval gate"
                    % (args.task, current.get("risk_level"),
                       patch.get("risk_level")),
                    lib.EXIT_POLICY,
                    {"task_id": args.task,
                     "from": current.get("risk_level"),
                     "to": patch.get("risk_level"),
                     "status": current.get("status")})
        # F6: a claimed/active task is owned by its claimant; another agent must
        # not rewrite its acceptance criteria or scope underneath it.
        if current.get("status") in CLAIM_LIVE_STATUSES:
            claim_file = lib.claim_path(pdir, args.task)
            live = lib.read_json(claim_file) if claim_file.is_file() else None
            if (isinstance(live, dict) and not lib.claim_is_expired(live)
                    and live.get("agent_id") != agent):
                raise lib.SwarmError(
                    "PERMISSION_DENIED",
                    "%s is held by %s; only the live claim holder may update it "
                    "(release or take over the claim first)"
                    % (args.task, live.get("agent_id")),
                    lib.EXIT_POLICY,
                    {"task_id": args.task, "holder": live.get("agent_id"),
                     "agent_id": agent,
                     "fencing_token": live.get("fencing_token")})
        merged = copy.deepcopy(current)
        for key, value in patch.items():
            merged[key] = value
        if merged.get("required_capabilities") is None:
            merged["required_capabilities"] = []
        _normalize_capabilities(merged.get("required_capabilities"))
        tasks_by_id = _tasks_map(pdir)
        errors = lib.validate_doc("task", merged)
        errors.extend(_semantic_errors(merged, tasks_by_id, project,
                                       self_id=args.task))
        if errors:
            raise lib.SwarmError(
                _semantic_error_code(errors) if not any(
                    "expected" in item or "missing re" in item for item in errors)
                else "SCHEMA_INVALID",
                "patched task is invalid: %s" % "; ".join(errors[:5]),
                lib.EXIT_USAGE, {"errors": errors})
        # v1.5: edits may not sneak a non-atomic task back in either.
        atomicity = task_atomicity_problems(merged)
        if atomicity:
            if not getattr(args, "allow_non_atomic", False):
                raise lib.SwarmError(
                    "NON_ATOMIC_TASK",
                    "patched task is not atomic: %s (split it, or pass "
                    "--allow-non-atomic --reason ...)" % "; ".join(atomicity[:3]),
                    lib.EXIT_USAGE,
                    {"problems": atomicity,
                     "hint": "validate_task.py split --task %s --file children.json"
                             % args.task})
            override = (getattr(args, "reason", None) or "").strip()
            if not override:
                raise lib.SwarmError(
                    "USAGE",
                    "--reason is required when --allow-non-atomic is used",
                    lib.EXIT_USAGE)
            merged["notes"] = ((merged.get("notes") or "").rstrip()
                               + "\nnon-atomic override: " + override).strip()
        written = lib.write_json_versioned(lib.task_path(pdir, args.task),
                                           merged, current.get("version"))
    lib.emit_event(pdir, project["project_id"], agent, ctx.client, ctx.session_id,
                   "task.updated",
                   "updated %s fields: %s" % (args.task, ", ".join(sorted(patch))),
                   task_id=args.task, details={"fields": sorted(patch)},
                   config=config)
    data = {"task": written, "patched_fields": sorted(patch)}
    lines = ["updated %s: %s" % (args.task, ", ".join(sorted(patch)))]
    return lib.Result("validate_task.update", project["project_id"], data, lines)


def _event_for_transition(from_status, to_status, approved=False):
    if to_status == "blocked":
        return "task.blocked"
    if to_status == "failed":
        return "task.failed"
    if to_status == "cancelled":
        return "task.cancelled"
    if to_status == "superseded":
        return "task.superseded"
    if to_status == "ready" and approved:
        return "task.approved"
    if to_status == "ready" and from_status == "blocked":
        return "task.unblocked"
    if to_status in ("review", "in_progress"):
        return "task.progress"
    return "task.updated"


def _submitted_deliveries(pdir, task_id):
    return [doc for doc in lib.all_deliveries(pdir)
            if doc.get("task_id") == task_id
            and doc.get("status") == "submitted"]


def cmd_transition(args, ctx):
    agent = ctx.require_agent()
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    config = ctx.config
    # v1.2: completed projects are read-only for task mutations.
    lib.ensure_project_writable(project, pdir, "task transition")
    target = args.to
    if target not in lib.TASK_STATUSES:
        raise lib.SwarmError("SEMANTIC_INVALID",
                             "unknown status %r (allowed: %s)"
                             % (target, ", ".join(lib.TASK_STATUSES)),
                             lib.EXIT_USAGE, {"status": target})
    reason = args.reason or ""
    approved = False
    with lib.lock(pdir, "task-{}".format(args.task),
                  timeout=lib.lock_timeout_of(config),
                  stale_seconds=lib.stale_lock_of(config)):
        current = lib.read_task(pdir, args.task)
        from_status = current.get("status")
        if from_status == target:
            raise lib.SwarmError("ILLEGAL_TRANSITION",
                                 "%s is already %s" % (args.task, target),
                                 lib.EXIT_USAGE,
                                 {"from": from_status, "to": target})
        if target == "completed":
            raise lib.SwarmError(
                "ILLEGAL_TRANSITION",
                "completed is only reachable through validate_delivery.py verify",
                lib.EXIT_USAGE, {"from": from_status, "to": target})
        allowed = MANUAL_TRANSITIONS.get(from_status, set())
        if from_status == "claimed" and target == "in_progress":
            raise lib.SwarmError(
                "ILLEGAL_TRANSITION",
                "claimed -> in_progress belongs to the claimant: use "
                "claim_task.py start --task %s" % args.task,
                lib.EXIT_USAGE, {"from": from_status, "to": target})
        if target not in allowed:
            raise lib.SwarmError(
                "ILLEGAL_TRANSITION",
                "illegal transition %s -> %s" % (from_status, target),
                lib.EXIT_USAGE, {"from": from_status, "to": target,
                                 "allowed": sorted(allowed)})
        policy = project.get("policy") or {}
        require_verification = bool(policy.get("require_verification", True))
        is_high = current.get("risk_level") == "high"
        merged = copy.deepcopy(current)
        # claim handling for statuses that must have no claim
        if target in CLAIM_NULL and current.get("claim") is not None:
            claim_file = lib.claim_path(pdir, args.task)
            if claim_file.is_file():
                live = lib.read_json(claim_file)
                expired = lib.claim_is_expired(live)
                if not expired and live.get("agent_id") != agent:
                    raise lib.SwarmError(
                        "ILLEGAL_TRANSITION",
                        "%s has a live claim held by %s; only the holder may "
                        "move it to %s (or release it first)"
                        % (args.task, live.get("agent_id"), target),
                        lib.EXIT_USAGE,
                        {"task_id": args.task, "holder": live.get("agent_id"),
                         "fencing_token": live.get("fencing_token")})
                if expired:
                    lib.archive_claim(pdir, live, "expired")
                else:
                    live = copy.deepcopy(live)
                    live["release_reason"] = reason or "auto-released by transition"
                    lib.archive_claim(pdir, live, "released")
                claim_file.unlink()
                lib.update_agent_tasks(pdir, live.get("agent_id"),
                                       remove=args.task)
            merged["claim"] = None
        # review requires a submitted delivery
        if target == "review" and not _submitted_deliveries(pdir, args.task):
            raise lib.SwarmError(
                "ILLEGAL_TRANSITION",
                "review requires a submitted delivery for %s (use "
                "validate_delivery.py submit)" % args.task,
                lib.EXIT_USAGE, {"task_id": args.task})
        # v1.4 approval gate: if a question about this task is already waiting
        # for the user, the answer must be recorded through approval.py answer.
        # Without an approval record the legacy --approve --approved-by path
        # keeps working unchanged (existing tests rely on it).
        if target == "ready" and from_status == "needs_approval":
            pending_approval = lib.approval_for_task(pdir, args.task)
            if (pending_approval is not None
                    and lib.is_approval_active(pending_approval)):
                raise lib.SwarmError(
                    "APPROVAL_PENDING",
                    "%s has a pending user question %s asked by %s until %s "
                    "(tasks %s); record the answer with approval.py answer "
                    "instead of transition --approve"
                    % (args.task, pending_approval.get("approval_id"),
                       pending_approval.get("requester_agent"),
                       pending_approval.get("expires_at"),
                       ", ".join(pending_approval.get("tasks") or [])),
                    lib.EXIT_USAGE,
                    {"task_id": args.task,
                     "approval_id": pending_approval.get("approval_id"),
                     "requester_agent": pending_approval.get("requester_agent"),
                     "holder_tasks": list(pending_approval.get("tasks") or []),
                     "expires_at": pending_approval.get("expires_at"),
                     "hint": "approval.py answer --project <P> --task %s "
                             "--decision approve --agent <requester> "
                             "--by \"user:<id>\"" % args.task})
        # high-risk approval gate
        approved_by = getattr(args, "approved_by", None)
        # F9: --approved-by records the human who approved, never a swarm agent.
        # Without this check an agent could fabricate "another agent approved"
        # and the legacy transition path would accept it as a user decision.
        if approved_by and lib.AGENT_ID_RE.match(str(approved_by)):
            raise lib.SwarmError(
                "PERMISSION_DENIED",
                "--approved-by must name the user who approved, not a swarm "
                "agent id (%r)" % (approved_by,),
                lib.EXIT_POLICY,
                {"task_id": args.task, "approved_by": approved_by,
                 "agent_id": agent})
        if target == "ready" and is_high and require_verification:
            approval = merged.get("approval") or {}
            if not approval.get("approved_by"):
                if not args.approve or not approved_by:
                    raise lib.SwarmError(
                        "APPROVAL_REQUIRED",
                        "%s is risk_level high: use transition --to ready "
                        "--approve --approved-by \"user:<id>\"" % args.task,
                        lib.EXIT_POLICY,
                        {"task_id": args.task, "from": from_status})
            if args.approve and approved_by:
                merged["approval"] = {
                    "required": True,
                    "approved_by": approved_by,
                    "approved_at": lib.ts_str(),
                    "note": reason or None,
                }
                approved = True
        if target == "needs_approval":
            approval = merged.get("approval") or {
                "required": True, "approved_by": None,
                "approved_at": None, "note": None,
            }
            approval["required"] = True
            merged["approval"] = approval
        # failed -> ready retry counter (A3)
        if from_status == "failed" and target == "ready":
            retry = merged.get("retry") or dict(DEFAULT_RETRY)
            count = int(retry.get("count") or 0)
            maximum = int(retry.get("max") or 0)
            if count + 1 > maximum:
                raise lib.SwarmError(
                    "RETRY_EXHAUSTED",
                    "%s exhausted its retries (%d/%d)" % (args.task, count, maximum),
                    lib.EXIT_POLICY,
                    {"task_id": args.task, "count": count, "max": maximum})
            retry = {"count": count + 1, "max": maximum}
            merged["retry"] = retry
        merged["status"] = target
        lib.write_json_versioned(lib.task_path(pdir, args.task), merged,
                                 current.get("version"))
    event_type = _event_for_transition(from_status, target, approved)
    details = {"from": from_status, "to": target, "reason": reason}
    if approved:
        details["approved_by"] = approved_by
    lib.emit_event(pdir, project["project_id"], agent, ctx.client, ctx.session_id,
                   event_type, "%s %s -> %s" % (args.task, from_status, target),
                   task_id=args.task, details=details, config=config)
    data = {"task_id": args.task, "from": from_status, "to": target,
            "event": event_type}
    lines = ["%s: %s -> %s" % (args.task, from_status, target)]
    return lib.Result("validate_task.transition", project["project_id"], data,
                      lines)


# --------------------------------------------------------------------------- #
# list / show
# --------------------------------------------------------------------------- #

def cmd_list(args, ctx):
    lib.require_home(ctx.home)
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    tasks_by_id = _tasks_map(pdir)
    rows = []
    for task in lib.all_tasks(pdir):
        if args.status and task.get("status") != args.status:
            continue
        if args.type and task.get("type") != args.type:
            continue
        claim = task.get("claim") or {}
        if args.assignee and claim.get("agent_id") != args.assignee:
            continue
        if args.ready_only:
            if task.get("status") != "ready" or task.get("claim") is not None:
                continue
            ok, _problems = lib.task_deps_satisfied(pdir, task, tasks_by_id)
            if not ok:
                continue
        rows.append({
            "task_id": task.get("task_id"),
            "title": task.get("title"),
            "type": task.get("type"),
            "status": task.get("status"),
            "priority": task.get("priority"),
            "risk_level": task.get("risk_level"),
            "estimated_cost": task.get("estimated_cost"),
            "claim_agent": claim.get("agent_id"),
            "updated_at": task.get("updated_at"),
        })
    rows.sort(key=lambda row: row["task_id"])
    data = {"tasks": rows, "count": len(rows)}
    lines = ["%s  %-11s %-13s p=%-3s %s"
             % (row["task_id"], row["type"], row["status"], row["priority"],
                row["title"]) for row in rows]
    if not lines:
        lines = ["no tasks match the filter"]
    return lib.Result("validate_task.list", project["project_id"], data, lines)


def cmd_show(args, ctx):
    lib.require_home(ctx.home)
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    task = lib.read_task(pdir, args.task)
    claim = None
    claim_file = lib.claim_path(pdir, args.task)
    if claim_file.is_file():
        claim = lib.read_json(claim_file)
    deliveries = [doc for doc in lib.all_deliveries(pdir)
                  if doc.get("task_id") == args.task]
    events = [event for event in lib.iter_events(pdir)
              if event.get("task_id") == args.task]
    data = {"task": task, "claim": claim, "deliveries": deliveries,
            "events": events}
    lines = [
        "%s  %s" % (task.get("task_id"), task.get("title")),
        "type=%s status=%s priority=%s risk=%s cost=%s version=%s"
        % (task.get("type"), task.get("status"), task.get("priority"),
           task.get("risk_level"), task.get("estimated_cost"),
           task.get("version")),
        "objective: %s" % task.get("objective"),
        "dependencies: %s" % (", ".join(task.get("dependencies") or []) or "none"),
        "claim: %s" % (claim.get("agent_id") + " until " + str(claim.get("lease_until"))
                       if claim else "none"),
        "deliveries: %d events: %d" % (len(deliveries), len(events)),
    ]
    return lib.Result("validate_task.show", project["project_id"], data, lines)


# --------------------------------------------------------------------------- #
# lint
# --------------------------------------------------------------------------- #

def _append(target, code, path, message):
    target.append({"code": code, "path": path, "message": message})


def _check_artifact(target, pdir, entry, path_label, code_missing, code_hash):
    path = entry.get("path")
    try:
        resolved = lib.resolve_artifact_path(pdir, path)
    except lib.SwarmError as exc:
        _append(target, code_missing, path_label, exc.message)
        return
    if not resolved.is_file():
        _append(target, code_missing, path_label, "artifact missing: %s" % path)
        return
    try:
        digest = lib.sha256_file(resolved)
        size = resolved.stat().st_size
    except OSError as exc:
        _append(target, code_missing, path_label, "cannot read %s: %s" % (path, exc))
        return
    if digest != entry.get("sha256") or size != entry.get("bytes"):
        _append(target, code_hash, path_label,
                "artifact hash/size mismatch for %s" % path)


def _validate_dir_docs(target, directory, pattern, schema_name, label):
    directory = pathlib.Path(directory)
    if not directory.is_dir():
        return []
    docs = []
    for path in sorted(directory.glob(pattern)):
        if not path.is_file():
            continue
        try:
            doc = lib.read_json(path)
        except lib.SwarmError as exc:
            _append(target, "SCHEMA_INVALID", "%s/%s" % (label, path.name),
                    exc.message)
            continue
        docs.append((path, doc))
        for error in lib.validate_doc(schema_name, doc):
            _append(target, "SCHEMA_INVALID", "%s/%s" % (label, path.name), error)
    return docs


def cmd_lint(args, ctx):
    lib.require_home(ctx.home)
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    config = ctx.config
    errors = []
    warnings = []
    counts = {}

    for error in lib.validate_doc("project", project):
        _append(errors, "SCHEMA_INVALID", "PROJECT.json", error)
    if project.get("status") not in lib.PROJECT_STATUSES:
        _append(errors, "PROJECT_ENUM", "PROJECT.json",
                "invalid status %r" % (project.get("status"),))
    if project.get("phase") not in lib.PROJECT_PHASES:
        _append(errors, "PROJECT_ENUM", "PROJECT.json",
                "invalid phase %r" % (project.get("phase"),))
    plan_version = project.get("plan_version")
    if plan_version is not None and (not isinstance(plan_version, int)
                                     or isinstance(plan_version, bool)
                                     or plan_version < 1):
        _append(errors, "PROJECT_ENUM", "PROJECT.json",
                "plan_version must be an integer >= 1")

    tasks = lib.all_tasks(pdir)
    tasks_by_id = lib.read_profile_tasks(tasks)
    counts["tasks"] = len(tasks)
    counts["tasks_by_status"] = lib.count_tasks_by_status(tasks)

    for task in tasks:
        task_id = task.get("task_id") or "?"
        for error in lib.validate_doc("task", task):
            _append(errors, "SCHEMA_INVALID", "board/tasks/%s.json" % task_id, error)
        task_atomicity = task_atomicity_problems(task)
        if task_atomicity:
            _append(warnings, "NON_ATOMIC_TASK",
                    "board/tasks/%s.json" % task_id,
                    "; ".join(task_atomicity[:3]))
        retry = task.get("retry")
        if isinstance(retry, dict):
            count = retry.get("count")
            maximum = retry.get("max")
            if (isinstance(count, int) and isinstance(maximum, int)
                    and count > maximum):
                _append(errors, "RETRY_OUT_OF_BOUNDS",
                        "board/tasks/%s.json" % task_id,
                        "retry.count %d > retry.max %d" % (count, maximum))
        deps = task.get("dependencies") or []
        for dep in deps:
            if lib.DEP_ID_RE.match(str(dep)) and dep not in tasks_by_id:
                _append(errors, "DEP_UNSATISFIED",
                        "board/tasks/%s.json" % task_id,
                        "dependency %s does not exist" % dep)
            elif dep in tasks_by_id and tasks_by_id[dep].get("status") in (
                    "cancelled", "superseded"):
                _append(errors, "DEP_FAILED",
                        "board/tasks/%s.json" % task_id,
                        "dependency %s is %s"
                        % (dep, tasks_by_id[dep].get("status")))
        status = task.get("status")
        claim = task.get("claim")
        if status in ("claimed", "in_progress"):
            if not isinstance(claim, dict):
                _append(errors, "CLAIM_INCONSISTENT",
                        "board/tasks/%s.json" % task_id,
                        "status %s requires a live claim" % status)
            else:
                claim_file = lib.claim_path(pdir, task_id)
                if not claim_file.is_file():
                    _append(errors, "CLAIM_INCONSISTENT",
                            "board/tasks/%s.json" % task_id,
                            "no live claim file for status %s" % status)
                else:
                    live = lib.read_json(claim_file)
                    if live.get("fencing_token") != claim.get("fencing_token"):
                        _append(errors, "CLAIM_FENCING_MISMATCH",
                                "board/tasks/%s.json" % task_id,
                                "task claim fencing_token != live claim")
        elif status in GATE_CLAIM_STATUSES and claim is not None:
            # F2-D: a claimed approval gate keeps status needs_approval and
            # embeds the claim of the agent that owns the user question; validate
            # that live claim exactly like a claimed task.
            if not isinstance(claim, dict):
                _append(errors, "CLAIM_INCONSISTENT",
                        "board/tasks/%s.json" % task_id,
                        "claim on an approval gate must be an object or null")
            else:
                claim_file = lib.claim_path(pdir, task_id)
                if not claim_file.is_file():
                    _append(errors, "CLAIM_INCONSISTENT",
                            "board/tasks/%s.json" % task_id,
                            "no live claim file for a claimed approval gate")
                else:
                    live = lib.read_json(claim_file)
                    if live.get("fencing_token") != claim.get("fencing_token"):
                        _append(errors, "CLAIM_FENCING_MISMATCH",
                                "board/tasks/%s.json" % task_id,
                                "task claim fencing_token != live claim")
        elif status in CLAIM_NULL_LINT and claim is not None:
            _append(errors, "CLAIM_INCONSISTENT",
                    "board/tasks/%s.json" % task_id,
                    "status %s must have claim = null" % status)
        if status == "review":
            submitted = _submitted_deliveries(pdir, task_id)
            if not submitted:
                _append(errors, "REVIEW_WITHOUT_DELIVERY",
                        "board/tasks/%s.json" % task_id,
                        "review requires a submitted delivery")
        if status == "dropped":
            # v1.10: a drop is only as useful as its recorded reason — the
            # reason is what stops a peer from redoing (or re-dropping) the
            # work. Warn, do not fail: the event log still carries it.
            if not str(task.get("notes") or "").strip():
                _append(warnings, "DROPPED_WITHOUT_REASON",
                        "board/tasks/%s.json" % task_id,
                        "dropped without a recorded reason in notes")
        if status == "completed":
            result = task.get("result")
            if not isinstance(result, dict) or not result.get("verified_by"):
                _append(errors, "COMPLETED_WITHOUT_VERIFIED_DELIVERY",
                        "board/tasks/%s.json" % task_id,
                        "completed requires result.verified_by")
            else:
                delivery_id = result.get("delivery_id")
                verified = [doc for doc in lib.all_deliveries(pdir)
                            if doc.get("delivery_id") == delivery_id
                            and doc.get("status") == "verified"
                            and doc.get("task_id") == task_id]
                if not verified:
                    _append(errors, "COMPLETED_WITHOUT_VERIFIED_DELIVERY",
                            "board/tasks/%s.json" % task_id,
                            "delivery %r is not verified" % (delivery_id,))
            if isinstance(result, dict):
                for entry in result.get("artifacts") or []:
                    _check_artifact(errors, pdir, entry,
                                    "board/tasks/%s.json" % task_id,
                                    "ARTIFACT_MISSING", "ARTIFACT_HASH_MISMATCH")
        if task.get("risk_level") == "high":
            approval = task.get("approval")
            if not isinstance(approval, dict) or approval.get("required") is not True:
                _append(errors, "HIGH_RISK_WITHOUT_APPROVAL",
                        "board/tasks/%s.json" % task_id,
                        "risk_level high requires approval.required = true")
            elif ((project.get("policy") or {}).get("require_verification", True)
                    and status in ("ready", "claimed", "in_progress", "review")
                    and not approval.get("approved_by")):
                _append(errors, "APPROVAL_MISSING",
                        "board/tasks/%s.json" % task_id,
                        "risk_level high task is active without approved_by")

    graph = {task_id: list(task.get("dependencies") or [])
             for task_id, task in tasks_by_id.items()}
    for cycle in lib.find_dependency_cycles(graph):
        _append(errors, "DEP_CYCLE", "board/tasks", "cycle: %s"
                % " -> ".join(cycle))

    live_claims = _validate_dir_docs(errors, pdir / "board" / "claims", "*.json",
                                     "claim", "board/claims")
    counts["live_claims"] = len(live_claims)
    now = lib.now_utc()
    for path, claim in live_claims:
        if claim.get("status") != "active":
            _append(errors, "CLAIM_INCONSISTENT", "board/claims/%s" % path.name,
                    "live claim files must store status active")
        if claim.get("task_id") not in tasks_by_id:
            _append(errors, "ORPHAN_CLAIM", "board/claims/%s" % path.name,
                    "claim references missing task %r" % (claim.get("task_id"),))
        else:
            task_status = tasks_by_id[claim["task_id"]].get("status")
            if task_status not in CLAIM_LIVE_STATUSES:
                _append(errors, "ORPHAN_CLAIM", "board/claims/%s" % path.name,
                        "task status is %r but a live claim exists" % task_status)
        try:
            expired = lib.parse_ts(claim.get("lease_until")) <= now
        except ValueError:
            expired = False
        if expired:
            _append(warnings, "STALE_LEASE", "board/claims/%s" % path.name,
                    "lease for %s expired at %s"
                    % (claim.get("task_id"), claim.get("lease_until")))
    history = _validate_dir_docs(errors, pdir / "board" / "claims" / "history",
                                 "*.json", "claim", "board/claims/history")
    counts["claim_history"] = len(history)

    deliveries = _validate_dir_docs(errors, pdir / "delivery", "DL-*.json",
                                    "delivery", "delivery")
    counts["deliveries"] = len(deliveries)
    for path, delivery in deliveries:
        task = tasks_by_id.get(delivery.get("task_id"))
        criteria = set(task.get("acceptance_criteria") or []) if task else set()
        delivered = set()
        for entry in delivery.get("acceptance") or []:
            delivered.add(entry.get("criterion"))
            if task is not None and entry.get("criterion") not in criteria:
                _append(warnings, "ACCEPTANCE_UNKNOWN_CRITERION",
                        "delivery/%s" % path.name,
                        "criterion %r is not on the task"
                        % (entry.get("criterion"),))
        if task is not None and delivered != criteria:
            _append(warnings, "ACCEPTANCE_MISMATCH",
                    "delivery/%s.json" % path.name,
                    "acceptance criteria set does not match the task")
        if delivery.get("status") != "rejected":
            # A rejected delivery is a historical record of a failed attempt;
            # after rework its artifact hashes legitimately differ. Keep the
            # record (and its lint warnings about acceptance) but do not fail
            # the project for a delivery nobody is claiming is current.
            for entry in delivery.get("artifacts") or []:
                _check_artifact(errors, pdir, entry, "delivery/%s" % path.name,
                                "ARTIFACT_MISSING", "ARTIFACT_HASH_MISMATCH")

    agents = _validate_dir_docs(errors, pdir / "agents", "A-*.json", "agent",
                                "agents")
    counts["agents"] = len(agents)
    decisions = _validate_dir_docs(errors, pdir / "decisions", "D-*.json",
                                   "decision", "decisions")
    counts["decisions"] = len(decisions)
    handoffs = _validate_dir_docs(errors, pdir / "handoffs", "*.json",
                                  "handoff", "handoffs")
    counts["handoffs"] = len(handoffs)
    pheromone = _validate_dir_docs(errors, pdir / "board" / "pheromone",
                                   "PH-*.json", "pheromone", "board/pheromone")
    counts["pheromone"] = len(pheromone)

    events_dir = pdir / "board" / "events"
    event_count = 0
    if events_dir.is_dir():
        for path in sorted(events_dir.glob("*.jsonl")):
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except OSError as exc:
                _append(errors, "EVENT_INVALID", "board/events/%s" % path.name,
                        str(exc))
                continue
            for lineno, line in enumerate(lines, 1):
                if not line.strip():
                    continue
                event_count += 1
                try:
                    doc = json.loads(line)
                except ValueError as exc:
                    _append(errors, "EVENT_INVALID",
                            "board/events/%s:%d" % (path.name, lineno),
                            "invalid JSON: %s" % exc)
                    continue
                for error in lib.validate_doc("event", doc):
                    _append(errors, "EVENT_INVALID",
                            "board/events/%s:%d" % (path.name, lineno), error)
                if doc.get("project_id") != project.get("project_id"):
                    _append(warnings, "EVENT_PROJECT_MISMATCH",
                            "board/events/%s:%d" % (path.name, lineno),
                            "event project_id differs from PROJECT.json")
    counts["events"] = event_count

    threshold = float(lib.config_get(config,
                                     "defaults.dedup_similarity_threshold", 0.6))
    open_tasks = [task for task in tasks if task.get("status") not in TERMINAL]
    seen_pairs = set()
    for index, left in enumerate(open_tasks):
        for right in open_tasks[index + 1:]:
            pair = tuple(sorted((left.get("task_id"), right.get("task_id"))))
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            similarity = lib.task_similarity(left, right)
            if similarity >= threshold:
                _append(warnings, "DUPLICATE_TASKS", "board/tasks",
                        "%s and %s look similar (%.3f)"
                        % (pair[0], pair[1], similarity))
    try:
        max_open = int(lib.config_get(config, "defaults.max_open_tasks", 60))
    except (TypeError, ValueError):
        max_open = 60
    if len(open_tasks) > max_open:
        _append(warnings, "BUDGET_OPEN_TASKS", "board/tasks",
                "%d open tasks > max_open_tasks %d"
                % (len(open_tasks), max_open))

    if args.strict:
        errors.extend({"code": item["code"] + "_STRICT",
                       "path": item["path"],
                       "message": item["message"]} for item in warnings)
        warnings = []

    counts["errors"] = len(errors)
    counts["warnings"] = len(warnings)
    report = {"errors": errors, "warnings": warnings, "counts": counts}
    data = report
    lines = ["lint %s: %d error(s), %d warning(s)"
             % (project.get("project_id"), len(errors), len(warnings))]
    for item in errors[:50]:
        lines.append("ERROR %s %s: %s"
                     % (item["code"], item["path"], item["message"]))
    for item in warnings[:50]:
        lines.append("WARN  %s %s: %s"
                     % (item["code"], item["path"], item["message"]))
    if errors:
        raise lib.SwarmError("LINT_FAILED",
                             "lint found %d error(s)" % len(errors),
                             lib.EXIT_USAGE, report)
    return lib.Result("validate_task.lint", project.get("project_id"), data,
                      lines)


# --------------------------------------------------------------------------- #
# split (v1.5): decompose one claimed task into atomic child tasks
# --------------------------------------------------------------------------- #

def cmd_split(args, ctx):
    agent = ctx.require_agent()
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    lib.ensure_project_writable(project, pdir, "task split")
    lib.require_deadline_allows_create(
        project, allow_delivery=bool(getattr(args, "allow_delivery_task", False)))
    config = ctx.config
    children = lib.read_json(args.file)
    if not isinstance(children, list) or not children:
        raise lib.SwarmError(
            "SCHEMA_INVALID",
            "children file must contain a non-empty JSON array of task drafts",
            lib.EXIT_USAGE, {"file": str(args.file)})
    if len(children) > 32:
        raise lib.SwarmError("SCHEMA_INVALID",
                             "at most 32 child tasks per split",
                             lib.EXIT_USAGE, {"count": len(children)})
    claim_file = lib.claim_path(pdir, args.task)
    claim = lib.read_json(claim_file) if claim_file.is_file() else None
    if claim is None or claim.get("agent_id") != agent:
        raise lib.SwarmError(
            "LEASE_LOST",
            "splitting %s requires the live claim held by %s; claim it first"
            % (args.task, agent),
            lib.EXIT_CONFLICT,
            {"task_id": args.task,
             "holder": (claim or {}).get("agent_id")})
    if lib.claim_is_expired(claim):
        raise lib.SwarmError("LEASE_EXPIRED",
                             "the claim on %s expired at %s"
                             % (args.task, claim.get("lease_until")),
                             lib.EXIT_CONFLICT, {"task_id": args.task})
    parent = lib.read_task(pdir, args.task)
    if parent.get("status") in lib.TERMINAL_TASK_STATUSES:
        raise lib.SwarmError(
            "ILLEGAL_TRANSITION",
            "cannot split %s while it is %r" % (args.task, parent.get("status")),
            lib.EXIT_USAGE, {"task_id": args.task,
                             "status": parent.get("status")})
    parent_deps = list(parent.get("dependencies") or [])
    # F5: children inherit the parent's risk level. Without this, the claimant of
    # a high-risk (needs_approval) task could split it into low-risk children that
    # skip the approval gate entirely. Children are re-gated with a fresh
    # approval.required = true (they must not inherit approved_by).
    parent_risk = parent.get("risk_level") or "low"
    normalized = []
    for index, draft in enumerate(children):
        if not isinstance(draft, dict):
            raise lib.SwarmError("SCHEMA_INVALID",
                                 "children[%d] must be a task draft object" % index,
                                 lib.EXIT_USAGE, {"index": index})
        child_risk = draft.get("risk_level") or "low"
        if _RISK_RANK.get(child_risk, 0) < _RISK_RANK.get(parent_risk, 0):
            draft = dict(draft)
            child_risk = parent_risk
            draft["risk_level"] = parent_risk
        if child_risk == "high":
            # A split must not smuggle an authored "approved_by" into a new
            # high-risk child: the approval gate is re-established from scratch.
            draft = dict(draft)
            draft["approval"] = {"required": True, "approved_by": None,
                                 "approved_at": None, "note": None}
        child = _normalize_task_draft(draft, project["project_id"], agent)
        child["parent_task_id"] = args.task
        child["dependencies"] = sorted(set(
            list(child.get("dependencies") or []) + parent_deps))
        atomicity = task_atomicity_problems(child)
        if atomicity:
            raise lib.SwarmError(
                "NON_ATOMIC_TASK",
                "children[%d] is not atomic: %s"
                % (index, "; ".join(atomicity[:3])),
                lib.EXIT_USAGE,
                {"index": index, "problems": atomicity})
        normalized.append(child)
    tasks_by_id = _tasks_map(pdir)
    for index, child in enumerate(normalized):
        child["status"] = _derive_status(child, True, tasks_by_id, project)
        errors = []
        errors.extend(lib.validate_doc("task", child))
        errors.extend(_semantic_errors(child, tasks_by_id, project))
        if errors:
            raise lib.SwarmError(
                "SCHEMA_INVALID",
                "children[%d] is invalid: %s" % (index, "; ".join(errors[:5])),
                lib.EXIT_USAGE, {"index": index, "errors": errors})
    written = []

    def _build_for(index):
        def build(task_id):
            doc = copy.deepcopy(normalized[index])
            doc["task_id"] = task_id
            errors = lib.validate_doc("task", doc)
            if errors:
                raise lib.SwarmError(
                    "SCHEMA_INVALID",
                    "generated child task is invalid: %s" % "; ".join(errors[:5]),
                    lib.EXIT_USAGE, {"errors": errors})
            return doc
        return build

    with lib.lock(pdir, "project", timeout=lib.lock_timeout_of(config),
                  stale_seconds=lib.stale_lock_of(config)):
        # F-03: re-read PROJECT.json under the same lock the completion gate
        # writes with; split publishes new tasks, so it obeys the same rule.
        fresh_project = lib.read_json(lib.project_json_path(pdir))
        lib.ensure_project_writable(fresh_project, pdir, "task split")
        lib.require_deadline_allows_create(
            fresh_project,
            allow_delivery=bool(getattr(args, "allow_delivery_task", False)))
        # F4: take the parent *task* lock (project -> task order, the same order
        # verify/claim/release use) so renew/start/release/transition cannot
        # interleave with the parent CAS. Claim publication and the parent
        # `blocked` write are one critical section; if the parent write fails the
        # published children are rolled back instead of staying on the market
        # while the parent is still in_progress.
        with lib.lock(pdir, "task-{}".format(args.task),
                      timeout=lib.lock_timeout_of(config),
                      stale_seconds=lib.stale_lock_of(config)):
            current = lib.read_task(pdir, args.task)
            if current.get("version") != parent.get("version"):
                raise lib.SwarmError(
                    "VERSION_CONFLICT",
                    "version conflict on %s: expected %s, found %s"
                    % (args.task, parent.get("version"),
                       current.get("version")),
                    lib.EXIT_CONFLICT,
                    {"task_id": args.task, "expected": parent.get("version"),
                     "actual": current.get("version")})
            if current.get("status") in lib.TERMINAL_TASK_STATUSES:
                raise lib.SwarmError(
                    "ILLEGAL_TRANSITION",
                    "cannot split %s while it is %r"
                    % (args.task, current.get("status")),
                    lib.EXIT_USAGE,
                    {"task_id": args.task, "status": current.get("status")})
            claimed = lib.read_json(claim_file) if claim_file.is_file() else None
            if claimed is None or claimed.get("agent_id") != agent:
                raise lib.SwarmError(
                    "LEASE_LOST",
                    "splitting %s requires the live claim held by %s; claim it "
                    "first" % (args.task, agent),
                    lib.EXIT_CONFLICT,
                    {"task_id": args.task,
                     "holder": (claimed or {}).get("agent_id")})
            if lib.claim_is_expired(claimed):
                raise lib.SwarmError(
                    "LEASE_EXPIRED",
                    "the claim on %s expired at %s"
                    % (args.task, claimed.get("lease_until")),
                    lib.EXIT_CONFLICT, {"task_id": args.task})
            try:
                # v1.10 write-ahead intent journal: the exception rollback
                # below covers failures this process sees; the journal covers
                # the crash it does not (kill/power loss between child
                # allocation and the parent write). ``swarm.py recover``
                # removes the orphaned children of any intent whose parent
                # never reached ``blocked``.
                intent_key = lib.new_intent_key("split-%s" % args.task)
                lib.begin_intent(pdir, intent_key, {
                    "command": "validate_task.split",
                    "agent_id": agent,
                    "task_id": args.task,
                    "files": [],
                    "expect_status": "blocked"})
                for index in range(len(normalized)):
                    written.append(lib.allocate_numbered(pdir, "task",
                                                         _build_for(index)))
                    lib.update_intent(pdir, intent_key, {
                        "files": ["board/tasks/%s.json" % doc["task_id"]
                                  for doc in written]})
                child_ids = [doc["task_id"] for doc in written]
                note = "split into %s: %s" % (", ".join(child_ids),
                                              getattr(args, "reason", None) or "")
                merged = copy.deepcopy(current)
                merged["status"] = "blocked"
                merged["claim"] = None
                merged["notes"] = ((merged.get("notes") or "").rstrip()
                                   + "\n" + note).strip()
                lib.write_json_versioned(lib.task_path(pdir, args.task),
                                         merged, current.get("version"))
                lib.finish_intent(pdir, intent_key)
            except Exception:
                # F4: no half-split state — remove any children already
                # published before the parent CAS/write failed.
                for doc in written:
                    try:
                        lib.task_path(pdir, doc["task_id"]).unlink()
                    except OSError:
                        pass
                lib.finish_intent(pdir, intent_key)
                raise
            lib.archive_claim(pdir, claimed, "released")
            try:
                claim_file.unlink()
            except OSError:
                pass
    lib.update_agent_tasks(pdir, agent, remove=args.task)
    for doc in written:
        lib.emit_event(pdir, project["project_id"], agent, ctx.client,
                       ctx.session_id, "task.created",
                       "created %s (split from %s): %s"
                       % (doc["task_id"], args.task, doc.get("title")),
                       task_id=doc["task_id"],
                       details={"parent_task_id": args.task,
                                "split_from": args.task},
                       config=config)
    lib.emit_event(pdir, project["project_id"], agent, ctx.client, ctx.session_id,
                   "task.updated",
                   "split %s into %s" % (args.task,
                                         ", ".join(d["task_id"] for d in written)),
                   task_id=args.task,
                   details={"split_into": [d["task_id"] for d in written],
                            "status": "blocked"},
                   config=config)
    data = {
        "parent_task_id": args.task,
        "parent_status": "blocked",
        "children": [{"task_id": d["task_id"], "title": d.get("title"),
                      "status": d.get("status"),
                      "dependencies": d.get("dependencies")} for d in written],
    }
    lines = ["split %s -> %s (parent blocked, claim released)"
             % (args.task, ", ".join(d["task_id"] for d in written))]
    return lib.Result("validate_task.split", project["project_id"], data, lines)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def add_subcommands(subparsers, top):
    check = lib.add_subcommand(subparsers, "check", "validate a task draft")
    check.add_argument("--file", required=True)
    check.set_defaults(handler=cmd_check)

    create = lib.add_subcommand(subparsers, "create", "create a validated task")
    create.add_argument("--file", required=True)
    create.add_argument("--dedup-mode", dest="dedup_mode", default="strict",
                        choices=["strict", "warn", "off"])
    create.add_argument("--ready", action="store_true")
    create.add_argument("--force", action="store_true")
    create.add_argument("--allow-delivery-task", dest="allow_delivery_task",
                        action="store_true",
                        help="A19: allow creating a task in the delivery "
                             "deadline tier (final/expired still refuse)")
    create.add_argument("--allow-non-atomic", dest="allow_non_atomic",
                        action="store_true",
                        help="v1.5: allow a non-atomic task (needs --reason; "
                             "recorded in notes and the created event)")
    create.add_argument("--reason")
    create.set_defaults(handler=cmd_create)

    update = lib.add_subcommand(subparsers, "update", "CAS patch a task")
    update.add_argument("--task", required=True)
    update.add_argument("--file", required=True)
    update.add_argument("--expect-version", dest="expect_version",
                        type=int, required=True)
    update.add_argument("--allow-non-atomic", dest="allow_non_atomic",
                        action="store_true")
    update.add_argument("--reason")
    update.set_defaults(handler=cmd_update)

    split = lib.add_subcommand(
        subparsers, "split",
        "v1.5: split a claimed task into atomic child tasks")
    split.add_argument("--task", required=True)
    split.add_argument("--file", required=True)
    split.add_argument("--reason")
    split.add_argument("--allow-delivery-task", dest="allow_delivery_task",
                       action="store_true")
    split.set_defaults(handler=cmd_split)

    transition = lib.add_subcommand(subparsers, "transition",
                                    "apply a legal manual status transition")
    transition.add_argument("--task", required=True)
    transition.add_argument("--to", required=True)
    transition.add_argument("--reason", required=True)
    transition.add_argument("--approve", action="store_true")
    transition.add_argument("--approved-by", dest="approved_by")
    transition.set_defaults(handler=cmd_transition)

    list_cmd = lib.add_subcommand(subparsers, "list", "list tasks")
    list_cmd.add_argument("--status")
    list_cmd.add_argument("--type")
    list_cmd.add_argument("--assignee")
    list_cmd.add_argument("--ready-only", dest="ready_only", action="store_true")
    list_cmd.set_defaults(handler=cmd_list)

    show = lib.add_subcommand(subparsers, "show", "show one task in full")
    show.add_argument("--task", required=True)
    show.set_defaults(handler=cmd_show)

    lint = lib.add_subcommand(subparsers, "lint",
                              "whole-project consistency report")
    lint.add_argument("--strict", action="store_true")
    lint.set_defaults(handler=cmd_lint)


def _handler(args, ctx):
    handler = getattr(args, "handler", None)
    if handler is None:
        raise lib.SwarmError(
            "USAGE",
            "a subcommand is required: "
            "check|create|update|transition|split|list|show|lint",
            lib.EXIT_USAGE)
    return handler(args, ctx)


def main(argv=None):
    return lib.run("validate_task", __doc__, add_subcommands, _handler, argv)


if __name__ == "__main__":
    sys.exit(main())
