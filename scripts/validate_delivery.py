#!/usr/bin/env python3
"""Check, submit, verify, reject and inspect deliveries.

Commands
--------
check    --file DELIVERY_JSON
submit   --task T --file DELIVERY_JSON
verify   (--delivery DL-### | --task T) [--by AGENT]
         [--allow-self-verify] [--dry-run]
reject   --task T --reason TEXT
show     --delivery DL-###
"""

from __future__ import annotations

import copy
import pathlib
import re
import sys

import swarmlib as lib

TEST_REQUIRED_TYPES = ("implementation", "testing", "integration")
CHECK_KEYS = ("artifacts_exist", "hashes_match", "tests_passed",
              "acceptance_complete")

# --------------------------------------------------------------------------- #
# Evidence quality gate (adapted from Agensh board-service/verifier.py)
#
# Verification is only as good as the evidence attached to it: an acceptance
# entry marked passed=True with "should work" or "TBD" is a claim, not a proof.
# Two checks apply to every acceptance entry:
#   1. no placeholder / weak wording ("tbd", "pending", "looks right",
#      "未验证", "应该可以", ...), and
#   2. a concrete anchor: a path, a #L line anchor, a symbol (::), a sha256, an
#      exit code, a file extension, or an explicit test/command reference.
# Failures are a usage error (exit 2) with code EVIDENCE_INVALID; nothing is
# written, so the submitter can fix the wording and retry.
# --------------------------------------------------------------------------- #

EXIT_USAGE_CODE = "EVIDENCE_INVALID"

# Exact placeholders (compared lowercased, after stripping surrounding space).
_EVIDENCE_EXACT_PLACEHOLDERS = (
    "tbd", "tba", "todo", "pending", "n/a", "na", "none", "null", "nil",
    "-", "--", "---", "…", "...", "?", "无", "暂无", "待补", "待定",
)

# Weak prefixes: rejected when the match ends on a non-alphabetic boundary, so
# "pendingness" is not treated as the placeholder "pending" (Agensh
# verifier.py:30-44 behaviour). Review F8: "pending review of ...", "TODO/待办"
# and similar review-shaped non-answers are placeholders too, not evidence.
_EVIDENCE_WEAK_PREFIXES = (
    "to be verified", "will verify", "not verified", "unverified",
    "should work", "should pass", "should be", "looks right", "looks correct",
    "looks good", "looks fine", "seems to work", "seems fine", "seems correct",
    "seems right", "obviously", "presumably", "pending", "todo", "tbd", "tba",
    "待办",
)

# Weak phrases that fail anywhere in the string (they hedge the evidence).
_EVIDENCE_WEAK_FRAGMENTS = (
    "should work", "should pass", "should be fine", "looks right",
    "looks correct", "looks good", "looks fine", "seems to work", "seems fine",
    "not verified", "unverified", "to be verified", "will verify",
    "未验证", "待验证", "应该可以", "应该没问题", "看起来", "似乎", "理论上",
    "大概", "估且", "姑且", "probably", "感觉没问题", "感觉还行", "待办",
)

# Review F8: a hedge that explicitly says it was *resolved* ("previously
# unverified branch, now covered by tests/x.py") is honest evidence, not a hedge.
_EVIDENCE_RESOLVED_FRAGMENTS = ("unverified", "not verified", "to be verified",
                                "will verify")
_EVIDENCE_RESOLVED_BEFORE_RE = re.compile(
    r"(?:previously|formerly|earlier|was|were|曾经|之前|此前)\s*$",
    re.IGNORECASE)
_EVIDENCE_RESOLVED_AFTER_RE = re.compile(
    r"(?:\bnow\b|\bsince\b|\bnowadays\b|已(?:经|被)?|现已).{0,60}?"
    r"(?:\bcovered\b|\bverified\b|\bpasses\b|\bpassing\b|\bfixed\b|\bgreen\b"
    r"|覆盖|验证|通过|修复)",
    re.IGNORECASE | re.DOTALL)

# At least one concrete anchor must be present. Review F8: a bare "/" is not an
# anchor on its own, and a failing exit code is not proof of success either.
_EVIDENCE_ANCHOR_RE = re.compile(
    r"#L?\d+"                                   # line anchor
    r"|::"                                      # symbol anchor
    r"|\bsha(?:256)?\s*[:=]\s*[0-9a-fA-F]{8,}"  # hash
    r"|\bexit(?:_code| code)?\s*[=:]?\s*0\b"    # a *successful* exit code only
    r"|\b\d+\s*(?:pass(?:ed)?|tests?)\b"        # "12 passed" / "3 tests"
    r"|\d+\s*个?测试(?:通过|全部通过)"            # "3 个测试通过"
    r"|\b[\w.\-/]+\.(?:md|txt|json|jsonl|py|js|ts|html|csv|log|out|png|jpg|"
    r"pdf|yml|yaml|toml|sh|ps1|sql)\b"          # file name with extension
    r"|\b(?:python|pytest|npm|pnpm|node|go|cargo|make|unittest)\b",  # command
    re.IGNORECASE,
)

# A cited non-zero exit code is a failed run, not evidence of the acceptance.
_NONZERO_EXIT_RE = re.compile(
    r"\bexit(?:_code| code)?\s*[=:]?\s*([1-9][0-9]*)\b", re.IGNORECASE)
_ZERO_EXIT_RE = re.compile(
    r"\bexit(?:_code| code)?\s*[=:]?\s*0\b", re.IGNORECASE)


def _is_placeholder_evidence(text):
    """True when *text* is only a placeholder (Agensh verifier.py:30-44)."""
    norm = " ".join(str(text or "").strip().lower().split())
    if not norm:
        return True
    if norm in _EVIDENCE_EXACT_PLACEHOLDERS:
        return True
    for prefix in _EVIDENCE_WEAK_PREFIXES:
        if norm == prefix:
            return True
        if norm.startswith(prefix):
            tail = norm[len(prefix):]
            if not tail or not tail[0].isalpha():
                return True
    return False


def _resolved_weakness(lowered, index, fragment):
    """True when a hedge fragment is explicitly reported as resolved (F8)."""
    if fragment not in _EVIDENCE_RESOLVED_FRAGMENTS:
        return False
    before = lowered[:index]
    if not _EVIDENCE_RESOLVED_BEFORE_RE.search(before):
        return False
    return _EVIDENCE_RESOLVED_AFTER_RE.search(lowered[index + len(fragment):]) is not None


def _weak_fragment_problem(lowered):
    """Return the first hedging fragment in *lowered* that is not resolved."""
    for fragment in _EVIDENCE_WEAK_FRAGMENTS:
        index = lowered.find(fragment)
        if index < 0:
            continue
        if _resolved_weakness(lowered, index, fragment):
            continue
        return fragment
    return None


def _evidence_problem(entry):
    """Return a human-readable problem string for one acceptance entry."""
    criterion = entry.get("criterion")
    text = " ".join(str(entry.get("evidence") or "").strip().split())
    label = "acceptance criterion %r" % (criterion,)
    if not text:
        return "%s has no evidence (cite a path, test output or hash)" % label
    lowered = text.lower()
    fragment = _weak_fragment_problem(lowered)
    if fragment is not None:
        return ("%s evidence is hedged (%r): state what was actually "
                "verified" % (label, fragment))
    if _is_placeholder_evidence(text):
        return ("%s evidence is a placeholder (%r): cite a concrete artifact, "
                "line anchor or test result" % (label, text[:60]))
    if _NONZERO_EXIT_RE.search(text) and not _ZERO_EXIT_RE.search(text):
        return ("%s evidence cites a failing exit code (%r): only a successful "
                "(exit 0) run is proof" % (label, text[:60]))
    if not _EVIDENCE_ANCHOR_RE.search(text):
        return ("%s evidence has no concrete anchor (%r): add a path with an "
                "extension, #L line, ::symbol, sha256, exit 0 or test command"
                % (label, text[:60]))
    return None


def _evidence_problems(delivery):
    problems = []
    for entry in delivery.get("acceptance") or []:
        problem = _evidence_problem(entry)
        if problem:
            problems.append(problem)
    return problems


# --------------------------------------------------------------------------- #
# Normalization and checks
# --------------------------------------------------------------------------- #

def _normalize_artifact(entry):
    artifact = dict(entry)
    if isinstance(artifact.get("path"), str):
        artifact["path"] = artifact["path"].replace("\\", "/")
    if isinstance(artifact.get("sha256"), str):
        artifact["sha256"] = artifact["sha256"].strip().lower()
    return artifact


def _normalize_delivery(draft, project_id, task_id, agent_id, status,
                        submitted_at=None, keep_verified=False):
    delivery = copy.deepcopy(draft)
    delivery["delivery_id"] = "DL-000"
    delivery["project_id"] = project_id
    delivery["task_id"] = task_id
    delivery["agent_id"] = agent_id
    delivery["status"] = status
    delivery.setdefault("summary", "")
    delivery["artifacts"] = [_normalize_artifact(item)
                             for item in (delivery.get("artifacts") or [])]
    delivery["tests"] = [dict(item) for item in (delivery.get("tests") or [])]
    for item in delivery["tests"]:
        if item.get("result_path") is None:
            item["result_path"] = None
        if item.get("command") is None:
            item["command"] = ""
    acceptance = []
    for item in delivery.get("acceptance") or []:
        entry = dict(item)
        if entry.get("evidence") is None:
            entry["evidence"] = ""
        acceptance.append(entry)
    delivery["acceptance"] = acceptance
    delivery.setdefault("known_limits", [])
    delivery.setdefault("follow_ups", [])
    delivery.setdefault("notes", "")
    delivery["checks"] = {key: False for key in CHECK_KEYS}
    delivery["submitted_at"] = submitted_at or lib.ts_str()
    delivery["verified_at"] = None
    delivery["verified_by"] = None
    if keep_verified:
        delivery["verified_at"] = draft.get("verified_at")
        delivery["verified_by"] = draft.get("verified_by")
    delivery["version"] = 1
    return delivery


def _compute_checks(pdir, delivery, task):
    """The four CONTRACT 4.6/7.7 checks, plus human-readable problems."""
    checks = {key: True for key in CHECK_KEYS}
    problems = []
    artifacts = delivery.get("artifacts") or []
    if not artifacts:
        checks["artifacts_exist"] = False
        checks["hashes_match"] = False
        problems.append("delivery contains no artifacts")
    for entry in artifacts:
        rel = entry.get("path")
        label = "artifact %r" % (rel,)
        try:
            # 策略 C：优先读 submit 时冻结的不可变 blob（免疫提交后并行写入/竞争版本）；
            # 旧交付无 blob 时回退活路径。
            resolved = lib.artifact_evidence_path(pdir, entry)
        except lib.SwarmError as exc:
            checks["artifacts_exist"] = False
            checks["hashes_match"] = False
            problems.append("%s: %s" % (label, exc.message))
            continue
        if not resolved.is_file():
            checks["artifacts_exist"] = False
            checks["hashes_match"] = False
            problems.append("%s does not exist" % label)
            continue
        try:
            digest = lib.sha256_file(resolved)
            size = resolved.stat().st_size
        except OSError as exc:
            checks["hashes_match"] = False
            problems.append("%s cannot be read: %s" % (label, exc))
            continue
        if digest != entry.get("sha256"):
            checks["hashes_match"] = False
            problems.append("%s sha256 mismatch (recorded %s, actual %s)"
                            % (label, entry.get("sha256"), digest))
        if size != entry.get("bytes"):
            checks["hashes_match"] = False
            problems.append("%s byte size mismatch (recorded %s, actual %s)"
                            % (label, entry.get("bytes"), size))
    tests = delivery.get("tests") or []
    task_type = (task or {}).get("type")
    # F11: a test record is evidence only when the command is reproducible and the
    # claimed exit code is recorded. A bare "passed": true with no command cannot
    # be re-run and therefore cannot prove anything.
    reproducible = []
    for entry in tests:
        command = str(entry.get("command") or "").strip()
        try:
            exit_code = int(entry.get("exit_code", 1))
        except (TypeError, ValueError):
            exit_code = 1
        if not command:
            checks["tests_passed"] = False
            problems.append(
                "test entry has no command to reproduce: record the command and "
                "its exit code (or drop the unproven test record)")
            continue
        if exit_code == 0:
            reproducible.append(entry)
    if task_type in TEST_REQUIRED_TYPES:
        if not reproducible:
            checks["tests_passed"] = False
            problems.append("task type %r requires at least one test with a "
                            "non-empty command and exit_code 0" % task_type)
    # A recorded test output is evidence only if it exists inside the project;
    # a dangling result_path means the run was never captured.
    for entry in tests:
        rel = entry.get("result_path")
        if not rel:
            continue
        try:
            resolved = lib.resolve_artifact_path(pdir, rel)
        except lib.SwarmError as exc:
            checks["tests_passed"] = False
            problems.append("test result_path %r: %s" % (rel, exc.message))
            continue
        if not resolved.is_file():
            checks["tests_passed"] = False
            problems.append("test result_path %r does not exist" % (rel,))
    criteria = set((task or {}).get("acceptance_criteria") or [])
    delivered = [entry.get("criterion") for entry in
                 (delivery.get("acceptance") or [])]
    delivered_set = set(delivered)
    if delivered_set != criteria:
        checks["acceptance_complete"] = False
        missing = criteria - delivered_set
        extra = delivered_set - criteria
        if missing:
            problems.append("acceptance criteria missing: %s"
                            % "; ".join(sorted(missing)))
        if extra:
            problems.append("acceptance criteria not on the task: %s"
                            % "; ".join(sorted(str(item) for item in extra)))
    for entry in delivery.get("acceptance") or []:
        if entry.get("passed") is not True:
            checks["acceptance_complete"] = False
            problems.append("acceptance criterion not passed: %r"
                            % (entry.get("criterion"),))
    return checks, problems


def _all_checks_pass(checks):
    return all(bool(checks.get(key)) for key in CHECK_KEYS)


def _latest_submitted(pdir, task_id):
    deliveries = [doc for doc in lib.all_deliveries(pdir)
                  if doc.get("task_id") == task_id
                  and doc.get("status") == "submitted"]
    if not deliveries:
        return None
    deliveries.sort(key=lambda doc: doc.get("delivery_id") or "")
    return deliveries[-1]


def _find_delivery(pdir, delivery_id):
    path = lib.delivery_path(pdir, delivery_id)
    if not path.is_file():
        raise lib.SwarmError("NOT_FOUND",
                             "delivery %r not found" % delivery_id,
                             lib.EXIT_NOT_FOUND, {"delivery_id": delivery_id})
    return lib.read_json(path)


# Review F-03: the project read-only / completion gate is pre-checked outside
# the lock, so every mutating write re-reads PROJECT.json under the lock it
# writes with (`update --status completed` writes under that same lock).
def _ensure_project_writable_locked(pdir, action):
    return lib.ensure_project_writable(
        lib.read_json(lib.project_json_path(pdir)), pdir, action)


def _conflict(code, message, details):
    return lib.SwarmError(code, message, lib.EXIT_CONFLICT, details)


def _discard_unreferenced_delivery(pdir, task_id, delivery):
    """Roll back a just-written delivery record (review F1-D).

    A concurrent verifier may have verified the freshly allocated delivery and
    completed the task already; deleting the record then would leave
    ``task.result.delivery_id`` dangling. Only remove a record that is still
    ``submitted`` and is not referenced by the completed task.
    """
    delivery_id = delivery.get("delivery_id")
    if not delivery_id:
        return
    path = lib.delivery_path(pdir, delivery_id)
    try:
        if not path.is_file():
            return
        on_disk = lib.read_json(path)
        if on_disk.get("status") != "submitted":
            return
        try:
            task = lib.read_task(pdir, task_id)
        except lib.SwarmError:
            task = {}
        if (task.get("result") or {}).get("delivery_id") == delivery_id:
            return
        path.unlink()
    except (OSError, lib.SwarmError):
        pass


# --------------------------------------------------------------------------- #
# check
# --------------------------------------------------------------------------- #

def cmd_check(args, ctx):
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    draft = lib.read_json(args.file)
    if not isinstance(draft, dict):
        raise lib.SwarmError("SCHEMA_INVALID",
                             "delivery draft must be a JSON object",
                             lib.EXIT_USAGE)
    task_id = draft.get("task_id")
    if not isinstance(task_id, str) or not lib.TASK_ID_RE.match(task_id):
        raise lib.SwarmError(
            "SCHEMA_INVALID",
            "delivery draft needs a concrete task_id (got %r)" % (task_id,),
            lib.EXIT_USAGE, {"task_id": task_id})
    task = lib.read_task(pdir, task_id)
    agent = draft.get("agent_id")
    if not isinstance(agent, str) or not lib.AGENT_ID_RE.match(agent):
        agent = ctx.agent_id or "A-other-check"
    delivery = _normalize_delivery(draft, project["project_id"], task_id,
                                   agent, "submitted")
    checks, problems = _compute_checks(pdir, delivery, task)
    delivery["checks"] = checks
    evidence = _evidence_problems(delivery)
    errors = list(lib.validate_doc("delivery", delivery))
    errors.extend(problems)
    data = {"checks": checks, "errors": errors, "evidence_errors": evidence,
            "valid": not errors and not evidence, "delivery": delivery}
    if evidence:
        raise lib.SwarmError(
            EXIT_USAGE_CODE,
            "delivery check failed on evidence: %s" % "; ".join(evidence[:5]),
            lib.EXIT_USAGE, data)
    if errors or not _all_checks_pass(checks):
        raise lib.SwarmError(
            "ACCEPTANCE_UNMET",
            "delivery check failed: %s" % "; ".join(errors[:5]),
            lib.EXIT_USAGE, data)
    lines = ["delivery check OK: %s (%d artifact(s), %d acceptance entry/entries)"
             % (task_id, len(delivery["artifacts"]),
                len(delivery["acceptance"]))]
    return lib.Result("validate_delivery.check", project["project_id"], data,
                      lines)


# --------------------------------------------------------------------------- #
# submit
# --------------------------------------------------------------------------- #

def cmd_submit(args, ctx):
    agent = ctx.require_agent()
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    config = ctx.config
    # v1.2: completed projects are read-only for delivery mutations.
    lib.ensure_project_writable(project, pdir, "delivery submit")
    task_id = args.task
    task = lib.read_task(pdir, task_id)
    claim_file = lib.claim_path(pdir, task_id)
    claim = lib.read_json(claim_file) if claim_file.is_file() else None
    if claim is None:
        raise lib.SwarmError("LEASE_LOST",
                             "submitting %s requires a live claim by %s"
                             % (task_id, agent),
                             lib.EXIT_CONFLICT, {"task_id": task_id})
    if claim.get("agent_id") != agent:
        raise lib.SwarmError(
            "LEASE_LOST",
            "%s is held by %s, not %s" % (task_id, claim.get("agent_id"), agent),
            lib.EXIT_CONFLICT,
            {"task_id": task_id, "holder": claim.get("agent_id")})
    if lib.claim_is_expired(claim):
        raise lib.SwarmError("LEASE_EXPIRED",
                             "the claim on %s expired at %s"
                             % (task_id, claim.get("lease_until")),
                             lib.EXIT_CONFLICT, {"task_id": task_id})
    if task.get("status") not in ("claimed", "in_progress"):
        raise lib.SwarmError(
            "ILLEGAL_TRANSITION",
            "cannot submit for %s while it is %r; claim and start it first"
            % (task_id, task.get("status")),
            lib.EXIT_USAGE,
            {"task_id": task_id, "status": task.get("status")})
    draft = lib.read_json(args.file)
    if not isinstance(draft, dict):
        raise lib.SwarmError("SCHEMA_INVALID",
                             "delivery draft must be a JSON object",
                             lib.EXIT_USAGE)
    delivery = _normalize_delivery(draft, project["project_id"], task_id,
                                   agent, "submitted")
    checks, problems = _compute_checks(pdir, delivery, task)
    delivery["checks"] = checks
    evidence = _evidence_problems(delivery)
    errors = lib.validate_doc("delivery", delivery)
    if errors:
        raise lib.SwarmError("SCHEMA_INVALID",
                             "delivery is invalid: %s" % "; ".join(errors[:5]),
                             lib.EXIT_USAGE, {"errors": errors})
    if evidence:
        raise lib.SwarmError(
            EXIT_USAGE_CODE,
            "delivery needs concrete evidence: %s" % "; ".join(evidence[:5]),
            lib.EXIT_USAGE,
            {"task_id": task_id, "evidence_errors": evidence})

    # 策略 C：冻结证据快照（content-addressed blob），交付记录 blob 路径。verify 对
    # blob 校验 → 免疫提交后的并行写入/竞争版本（TOCTOU）。**非破坏性**：活文件原样保留。
    # 此刻 _compute_checks 已通过（活文件 == 记录哈希），快照冻结的正是这份交付物。
    for entry in delivery.get("artifacts") or []:
        sha = entry.get("sha256")
        if not sha:
            continue
        try:
            resolved = lib.resolve_artifact_path(pdir, entry.get("path"))
            lib.snapshot_artifact_blob(pdir, resolved, sha)
            entry["blob"] = "artifacts/.blobs/%s" % sha
        except (lib.SwarmError, OSError):
            # 快照失败不阻断提交：无 blob 时 verify 回退活路径（旧行为），保持健壮。
            pass

    # v1.10 verify-round budget (borrowed from dsh-superagent's automated
    # review-round ceiling): submit/verify ping-pong has no built-in
    # terminator — the submitter keeps re-submitting and verifiers keep
    # rejecting, burning the whole swarm on one task. Each rejected delivery
    # is one round; once ``max_verify_rounds`` rounds are rejected, another
    # submission is refused and the task must be escalated to a human decision
    # or closed. No silent bypass: the config key is the only knob.
    max_rounds = int(lib.config_get(config, "defaults.max_verify_rounds", 3) or 3)
    prior_deliveries = [doc for doc in lib.all_deliveries(pdir)
                        if doc.get("task_id") == task_id]
    rejected_rounds = [doc for doc in prior_deliveries
                       if doc.get("status") == "rejected"]
    verify_round = len(prior_deliveries) + 1
    if len(rejected_rounds) >= max_rounds:
        raise lib.SwarmError(
            "VERIFY_ROUNDS_EXHAUSTED",
            "%s already burned %d rejected delivery rounds "
            "(max_verify_rounds=%d); escalate to the user: validate_task.py "
            "transition --task %s --to needs_approval --reason \"verify rounds "
            "exhausted\", then approval.py ask — or close it (claim_task.py "
            "drop / transition --to cancelled)"
            % (task_id, len(rejected_rounds), max_rounds, task_id),
            lib.EXIT_POLICY,
            {"task_id": task_id,
             "rejected_rounds": len(rejected_rounds),
             "max_verify_rounds": max_rounds,
             "next": ["transition --to needs_approval", "approval.py ask",
                      "claim_task.py drop", "transition --to cancelled"]})
    last_allowed_round = (len(rejected_rounds) == max_rounds - 1)

    def build(delivery_id):
        generated = copy.deepcopy(delivery)
        generated["delivery_id"] = delivery_id
        return generated

    # v1.10 write-ahead intent journal: covers the crash window between the
    # delivery allocation and the task CAS to ``review``. The exception
    # rollback below only runs when this process is alive to see the failure.
    intent_key = lib.new_intent_key("submit-%s" % task_id)
    lib.begin_intent(pdir, intent_key, {
        "command": "validate_delivery.submit",
        "agent_id": agent,
        "task_id": task_id,
        "files": [],
        "expect_status": "review"})
    with lib.lock(pdir, "project", timeout=lib.lock_timeout_of(config),
                  stale_seconds=lib.stale_lock_of(config)):
        _ensure_project_writable_locked(pdir, "delivery submit")
        written = lib.allocate_numbered(pdir, "delivery", build)
        lib.update_intent(pdir, intent_key, {
            "files": ["delivery/%s.json" % written["delivery_id"]]})
    try:
        released_claim = None
        claim_cleanup_warnings = []
        with lib.lock(pdir, "task-{}".format(task_id),
                      timeout=lib.lock_timeout_of(config),
                      stale_seconds=lib.stale_lock_of(config)):
            current = lib.read_task(pdir, task_id)
            if current.get("status") not in ("claimed", "in_progress"):
                raise lib.SwarmError(
                    "ILLEGAL_TRANSITION",
                    "cannot submit for %s while it is %r"
                    % (task_id, current.get("status")),
                    lib.EXIT_USAGE,
                    {"task_id": task_id, "status": current.get("status")})
            merged = copy.deepcopy(current)
            merged["status"] = "review"
            # v1.11 handoff: submitting finishes *this holder's* work. Release
            # the claim immediately so a verifier (or a replacement worker after
            # a rejection) can act; holding a 30-minute lease through review was
            # exactly what made other clients' agents sit and wait.
            claim_file = lib.claim_path(pdir, task_id)
            pending_claim = lib.read_json(claim_file) if claim_file.is_file() else None
            merged["claim"] = None
            lib.write_json_versioned(lib.task_path(pdir, task_id), merged,
                                     current.get("version"))
            if pending_claim is not None:
                released_claim = pending_claim
                try:
                    lib.archive_claim(pdir, pending_claim, "handoff_to_review")
                except Exception as exc:  # pragma: no cover - I/O failure path
                    claim_cleanup_warnings.append(
                        "task moved to review but its claim history write failed: %s"
                        % exc)
                try:
                    claim_file.unlink()
                except OSError as exc:  # pragma: no cover - I/O failure path
                    claim_cleanup_warnings.append(
                        "task moved to review but its claim file could not be "
                        "removed: %s" % exc)
    except Exception:
        # F1-D: rollback must not delete a delivery another verifier already
        # verified (and that the completed task now references).
        _discard_unreferenced_delivery(pdir, task_id, written)
        lib.finish_intent(pdir, intent_key)
        raise
    lib.finish_intent(pdir, intent_key)
    lib.update_agent_tasks(pdir, agent, remove=task_id)
    if released_claim is not None:
        lib.emit_event(pdir, project["project_id"], agent, ctx.client,
                       ctx.session_id, "task.released",
                       "released %s on submit: handoff to review/verification"
                       % task_id,
                       task_id=task_id,
                       details={"reason": "delivery_submitted_handoff",
                                "claim_seq": released_claim.get("claim_seq"),
                                "fencing_token": released_claim.get("fencing_token")},
                       config=config)
    lib.emit_event(pdir, project["project_id"], agent, ctx.client, ctx.session_id,
                   "delivery.submitted",
                   "submitted %s for %s" % (written["delivery_id"], task_id),
                   task_id=task_id,
                   details={"delivery_id": written["delivery_id"],
                            "checks": checks,
                            "verify_round": verify_round},
                   config=config)
    if last_allowed_round:
        # v1.10: this submission is the final allowed round; a rejection here
        # locks the task behind VERIFY_ROUNDS_EXHAUSTED. Make that visible to
        # the whole swarm now, while there is still a round left to spend.
        lib.emit_event(pdir, project["project_id"], agent, ctx.client,
                       ctx.session_id, "budget.warning",
                       "%s is on its last verify round (%d/%d); one more "
                       "rejection escalates to the user"
                       % (task_id, max_rounds, max_rounds),
                       task_id=task_id,
                       details={"kind": "verify_rounds",
                                "round": max_rounds,
                                "max_verify_rounds": max_rounds},
                       config=config)
    data = {"delivery": written, "checks": checks,
            "problems": problems, "task_status": "review",
            "verify_round": verify_round,
            "claim_released": released_claim is not None,
            "claim_cleanup_warnings": claim_cleanup_warnings,
            "rejected_rounds": len(rejected_rounds),
            "max_verify_rounds": max_rounds}
    lines = ["submitted %s for %s (checks: %s)"
             % (written["delivery_id"], task_id,
                ", ".join("%s=%s" % (key, checks[key]) for key in CHECK_KEYS))]
    if released_claim is not None:
        lines.append("released the claim: handoff to review/verification "
                     "(other agents can verify or pick it up after a rejection)")
    return lib.Result("validate_delivery.submit", project["project_id"], data,
                      lines)


# --------------------------------------------------------------------------- #
# verify
# --------------------------------------------------------------------------- #

def _verify_context(args, ctx):
    actor = ctx.require_agent()
    verifier = getattr(args, "by", None) or actor
    if not lib.AGENT_ID_RE.match(verifier):
        raise lib.SwarmError("SEMANTIC_INVALID",
                             "--by must be a valid agent id (got %r)" % verifier,
                             lib.EXIT_USAGE, {"by": verifier})
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    # v1.2: completed projects are read-only for delivery mutations.
    lib.ensure_project_writable(project, pdir, "delivery verify")
    # Accountability: the verifier must be a registered swarm participant. A
    # fabricated --by would otherwise make "verified_by" meaningless.
    if lib.read_agent(pdir, verifier) is None:
        raise lib.SwarmError(
            "AGENT_NOT_FOUND",
            "%r is not a registered agent in this project; run "
            "discover_project.py enter/join first" % verifier,
            lib.EXIT_NOT_FOUND, {"verifier": verifier})
    if getattr(args, "delivery", None):
        delivery = _find_delivery(pdir, args.delivery)
    elif getattr(args, "task", None):
        delivery = _latest_submitted(pdir, args.task)
        if delivery is None:
            raise lib.SwarmError(
                "NOT_FOUND",
                "no submitted delivery for task %s" % args.task,
                lib.EXIT_NOT_FOUND, {"task_id": args.task})
    else:
        raise lib.SwarmError("USAGE",
                             "provide --delivery DL-### or --task T",
                             lib.EXIT_USAGE)
    task = lib.read_task(pdir, delivery.get("task_id"))
    return actor, verifier, project, pdir, delivery, task


def _verification_errors(pdir, project, delivery, task, verifier,
                         allow_self_verify):
    errors = []
    for error in lib.validate_doc("delivery", delivery):
        errors.append("schema: %s" % error)
    if delivery.get("task_id") != task.get("task_id"):
        errors.append("delivery task_id does not match the task")
    if delivery.get("project_id") != project.get("project_id"):
        errors.append("delivery project_id does not match the project")
    if delivery.get("status") != "submitted":
        errors.append("delivery status is %r, expected 'submitted'"
                      % delivery.get("status"))
    checks, problems = _compute_checks(pdir, delivery, task)
    errors.extend(problems)
    # Evidence gate: verify must not accept hedged or anchorless evidence, even
    # when it was written straight into the delivery file.
    errors.extend("evidence: %s" % item
                  for item in _evidence_problems(delivery))
    policy = project.get("policy") or {}
    risk_level = task.get("risk_level")
    if risk_level == "high":
        require_independent = bool(
            policy.get("require_independent_verification_for_high_risk", True))
    else:
        require_independent = bool(policy.get("require_verification", True))
    # F11: verification is not a rubber stamp. High risk always needs an
    # independent verifier, and low/medium may not be produced and verified
    # end-to-end by the same agent either — unless the caller explicitly passes
    # --allow-self-verify (which is recorded in the event details below).
    if (require_independent and verifier == delivery.get("agent_id")
            and not allow_self_verify):
        return checks, errors, lib.SwarmError(
            "PERMISSION_DENIED",
            "risk_level %s requires independent verification; --by %s is the "
            "submitter (pass --allow-self-verify only with explicit approval)"
            % (risk_level or "unknown", verifier),
            lib.EXIT_POLICY,
            {"task_id": task.get("task_id"), "verifier": verifier,
             "submitter": delivery.get("agent_id"),
             "risk_level": risk_level,
             "allow_self_verify_flag": "--allow-self-verify"})
    return checks, errors, None


def cmd_verify(args, ctx):
    actor, verifier, project, pdir, delivery, task = _verify_context(args, ctx)
    config = ctx.config
    checks, errors, permission_error = _verification_errors(
        pdir, project, delivery, task, verifier,
        bool(getattr(args, "allow_self_verify", False)))
    if permission_error is not None:
        raise permission_error
    dry_run = bool(getattr(args, "dry_run", False))
    data = {
        "delivery_id": delivery.get("delivery_id"),
        "task_id": task.get("task_id"),
        "verifier": verifier,
        "checks": checks,
        "errors": errors,
        "dry_run": dry_run,
        "would_pass": not errors and _all_checks_pass(checks),
    }
    if errors or not _all_checks_pass(checks):
        if dry_run:
            raise lib.SwarmError(
                "ACCEPTANCE_UNMET",
                "verification would fail: %s" % "; ".join(errors[:5]),
                lib.EXIT_USAGE, data)
        # Fail path: delivery rejected, task back to ready (no holder).
        # F1-D: the checks above run outside the locks. Re-read task + delivery
        # state under the locks before writing: a delivery another verifier
        # already turned `verified` must never be flipped back to `rejected`, and
        # a completed/terminal task must never be flipped back to in_progress.
        # Lock order stays project -> task, exactly like the pass path.
        retired_holder = None
        with lib.lock(pdir, "project", timeout=lib.lock_timeout_of(config),
                      stale_seconds=lib.stale_lock_of(config)):
            _ensure_project_writable_locked(pdir, "delivery verify")
            current_delivery = _find_delivery(pdir,
                                              delivery.get("delivery_id"))
            if current_delivery.get("status") != "submitted":
                raise _conflict(
                    "DELIVERY_STATE_CONFLICT",
                    "delivery %s is %r, expected submitted; refusing to "
                    "overwrite it" % (delivery.get("delivery_id"),
                                      current_delivery.get("status")),
                    {"delivery_id": delivery.get("delivery_id"),
                     "delivery_status": current_delivery.get("status")})
            with lib.lock(pdir, "task-{}".format(task["task_id"]),
                          timeout=lib.lock_timeout_of(config),
                          stale_seconds=lib.stale_lock_of(config)):
                current_task = lib.read_task(pdir, task["task_id"])
                if current_task.get("status") not in ("review", "in_progress"):
                    raise _conflict(
                        "DELIVERY_STATE_CONFLICT",
                        "cannot reject %s: task %s is %r, expected "
                        "review/in_progress"
                        % (delivery.get("delivery_id"), task["task_id"],
                           current_task.get("status")),
                        {"delivery_id": delivery.get("delivery_id"),
                         "task_id": task["task_id"],
                         "task_status": current_task.get("status")})
                rejected = copy.deepcopy(current_delivery)
                rejected["status"] = "rejected"
                rejected["checks"] = checks
                rejected["verified_at"] = lib.ts_str()
                rejected["verified_by"] = verifier
                lib.write_json_versioned(
                    lib.delivery_path(pdir, delivery.get("delivery_id")),
                    rejected, current_delivery.get("version"))
                if current_task.get("status") == "review":
                    merged = copy.deepcopy(current_task)
                    # v1.11: a rejected delivery goes back to the ready pool with
                    # no holder, so the author (or any other agent) can claim it
                    # immediately instead of waiting for a dead 30-minute lease.
                    merged["status"] = "ready"
                    claim_file = lib.claim_path(pdir, task["task_id"])
                    pending_claim = (lib.read_json(claim_file)
                                     if claim_file.is_file() else None)
                    merged["claim"] = None
                    lib.write_json_versioned(
                        lib.task_path(pdir, task["task_id"]), merged,
                        current_task.get("version"))
                    if pending_claim is not None:
                        retired_holder = pending_claim.get("agent_id")
                        try:
                            lib.archive_claim(pdir, pending_claim, "rejected")
                        except Exception:
                            pass
                        try:
                            claim_file.unlink()
                        except OSError:
                            pass
        if retired_holder is not None:
            lib.update_agent_tasks(pdir, retired_holder,
                                   remove=task["task_id"])
            lib.emit_event(pdir, project["project_id"], actor, ctx.client,
                           ctx.session_id, "task.released",
                           "released %s after rejection: back to the ready pool"
                           % task["task_id"],
                           task_id=task["task_id"],
                           details={"reason": "rejected_handoff",
                                    "holder": retired_holder},
                           config=config)
        lib.emit_event(pdir, project["project_id"], actor, ctx.client,
                       ctx.session_id, "delivery.rejected",
                       "rejected %s for %s: %s"
                       % (delivery.get("delivery_id"), task["task_id"],
                          "; ".join(errors[:3]) or "checks failed"),
                       task_id=task["task_id"],
                       details={"delivery_id": delivery.get("delivery_id"),
                                "checks": checks, "errors": errors},
                       config=config)
        raise lib.SwarmError(
            "ACCEPTANCE_UNMET",
            "verification failed: %s" % "; ".join(errors[:5]),
            lib.EXIT_USAGE, data)

    if dry_run:
        data["would_pass"] = True
        return lib.Result(
            "validate_delivery.verify", project["project_id"], data,
            ["dry-run: %s would verify %s (no writes performed)"
             % (verifier, delivery.get("delivery_id"))])

    # Pass path.
    now = lib.ts_str()
    with lib.lock(pdir, "project", timeout=lib.lock_timeout_of(config),
                  stale_seconds=lib.stale_lock_of(config)):
        _ensure_project_writable_locked(pdir, "delivery verify")
        current_delivery = _find_delivery(pdir, delivery.get("delivery_id"))
        if current_delivery.get("status") != "submitted":
            # F1-D: only a submitted delivery may be verified. This also keeps a
            # second concurrent verifier from rewriting a verified/rejected record.
            raise _conflict(
                "DELIVERY_STATE_CONFLICT",
                "delivery %s is %r, expected submitted; it cannot be verified "
                "again" % (delivery.get("delivery_id"),
                           current_delivery.get("status")),
                {"delivery_id": delivery.get("delivery_id"),
                 "delivery_status": current_delivery.get("status")})
        verified = copy.deepcopy(current_delivery)
        verified["status"] = "verified"
        verified["checks"] = checks
        verified["verified_at"] = now
        verified["verified_by"] = verifier
        written_delivery = lib.write_json_versioned(
            lib.delivery_path(pdir, delivery.get("delivery_id")), verified,
            current_delivery.get("version"))
    claim_cleanup_warnings = []
    retired_claim = None
    try:
        with lib.lock(pdir, "task-{}".format(task["task_id"]),
                      timeout=lib.lock_timeout_of(config),
                      stale_seconds=lib.stale_lock_of(config)):
            current = lib.read_task(pdir, task["task_id"])
            # F1-D: completed/terminal is final; never rewrite it back to
            # completed from a stale verification snapshot.
            if current.get("status") not in ("review", "in_progress"):
                raise _conflict(
                    "DELIVERY_STATE_CONFLICT",
                    "cannot complete %s: task is %r, expected review/in_progress"
                    % (task["task_id"], current.get("status")),
                    {"task_id": task["task_id"],
                     "task_status": current.get("status"),
                     "delivery_id": written_delivery.get("delivery_id")})
            evidence = []
            for entry in (written_delivery.get("acceptance") or []):
                value = entry.get("evidence")
                if value and value not in evidence:
                    evidence.append(value)
            if not evidence:
                evidence = [entry.get("path") for entry in
                            (written_delivery.get("artifacts") or [])]
            result = {
                "summary": written_delivery.get("summary") or "",
                "artifacts": list(written_delivery.get("artifacts") or []),
                "evidence": evidence,
                "tests": list(written_delivery.get("tests") or []),
                "known_limits": list(written_delivery.get("known_limits") or []),
                "follow_ups": list(written_delivery.get("follow_ups") or []),
                "delivery_id": written_delivery.get("delivery_id"),
                "verified_by": verifier,
                "verified_at": now,
            }
            merged = copy.deepcopy(current)
            merged["status"] = "completed"
            merged["result"] = result
            claim_file = lib.claim_path(pdir, task["task_id"])
            pending_claim = lib.read_json(claim_file) if claim_file.is_file() else None
            merged["claim"] = None
            # F3: write the terminal task *before* retiring the claim. If this
            # write fails, the claim is still live (retryable) and the delivery
            # rollback below restores `submitted` — no dead claim, no leaked
            # capacity slot. Only a completed task may consume the claim.
            lib.write_json_versioned(lib.task_path(pdir, task["task_id"]),
                                     merged, current.get("version"))
            if pending_claim is not None:
                retired_claim = pending_claim
                try:
                    lib.archive_claim(pdir, pending_claim, "completed")
                except Exception as exc:  # pragma: no cover - I/O failure path
                    claim_cleanup_warnings.append(
                        "task completed but its claim history write failed: %s"
                        % exc)
                try:
                    claim_file.unlink()
                except OSError as exc:  # pragma: no cover - I/O failure path
                    claim_cleanup_warnings.append(
                        "task completed but its claim file could not be removed: "
                        "%s" % exc)
    except Exception:
        # Roll the delivery back so a retry is possible, unless the completed task
        # already references it (F1-D: never erase referenced evidence).
        try:
            with lib.lock(pdir, "project",
                          timeout=lib.lock_timeout_of(config),
                          stale_seconds=lib.stale_lock_of(config)):
                rollback = lib.read_json(
                    lib.delivery_path(pdir, written_delivery["delivery_id"]))
                try:
                    task_now = lib.read_task(pdir, task["task_id"])
                except lib.SwarmError:
                    task_now = {}
                referenced = ((task_now.get("result") or {}).get("delivery_id")
                              == written_delivery["delivery_id"])
                if rollback.get("status") == "verified" and not referenced:
                    rollback["status"] = "submitted"
                    rollback["verified_at"] = None
                    rollback["verified_by"] = None
                    lib.write_json_versioned(
                        lib.delivery_path(pdir,
                                          written_delivery["delivery_id"]),
                        rollback, rollback.get("version"))
        except Exception:
            pass
        raise
    if retired_claim is not None:
        # F3: release the holder's capacity slot once the task is terminal, even
        # if the claim file cleanup above only partially succeeded.
        lib.update_agent_tasks(pdir, retired_claim.get("agent_id"),
                               remove=task["task_id"])
    lib.emit_event(pdir, project["project_id"], actor, ctx.client, ctx.session_id,
                   "delivery.verified",
                   "verified %s for %s" % (written_delivery["delivery_id"],
                                           task["task_id"]),
                   task_id=task["task_id"],
                   details={"delivery_id": written_delivery["delivery_id"],
                            "verified_by": verifier, "checks": checks,
                            "allow_self_verify": bool(
                                getattr(args, "allow_self_verify", False)),
                            "claim_cleanup_warnings": claim_cleanup_warnings},
                   config=config)
    lib.emit_event(pdir, project["project_id"], actor, ctx.client, ctx.session_id,
                   "task.completed",
                   "completed %s via %s" % (task["task_id"],
                                            written_delivery["delivery_id"]),
                   task_id=task["task_id"],
                   details={"delivery_id": written_delivery["delivery_id"],
                            "verified_by": verifier},
                   config=config)
    data = {"delivery": written_delivery,
            "task_id": task["task_id"],
            "task_status": "completed",
            "checks": checks,
            "verifier": verifier,
            "warnings": claim_cleanup_warnings}
    lines = ["verified %s for %s -> completed"
             % (written_delivery["delivery_id"], task["task_id"])]
    return lib.Result("validate_delivery.verify", project["project_id"], data,
                      lines)


# --------------------------------------------------------------------------- #
# reject / show
# --------------------------------------------------------------------------- #

def cmd_reject(args, ctx):
    actor = ctx.require_agent()
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    config = ctx.config
    # v1.2: completed projects are read-only for delivery mutations.
    lib.ensure_project_writable(project, pdir, "delivery reject")
    task_id = args.task
    reason = (args.reason or "").strip()
    if not reason:
        raise lib.SwarmError("USAGE", "--reason is required", lib.EXIT_USAGE)
    task = lib.read_task(pdir, task_id)
    delivery = _latest_submitted(pdir, task_id)
    if delivery is None:
        raise lib.SwarmError("NOT_FOUND",
                             "no submitted delivery for task %s" % task_id,
                             lib.EXIT_NOT_FOUND, {"task_id": task_id})
    now = lib.ts_str()
    # F1-D: never flip a completed/terminal task back to in_progress. State is
    # re-read under the locks (the checks above run outside them).
    was_review = False
    with lib.lock(pdir, "task-{}".format(task_id),
                  timeout=lib.lock_timeout_of(config),
                  stale_seconds=lib.stale_lock_of(config)):
        current_task = lib.read_task(pdir, task_id)
        if current_task.get("status") not in ("review", "in_progress"):
            raise _conflict(
                "DELIVERY_STATE_CONFLICT",
                "cannot reject a delivery for %s while the task is %r, expected "
                "review/in_progress" % (task_id, current_task.get("status")),
                {"task_id": task_id,
                 "task_status": current_task.get("status")})
        was_review = current_task.get("status") == "review"
    with lib.lock(pdir, "project", timeout=lib.lock_timeout_of(config),
                  stale_seconds=lib.stale_lock_of(config)):
        _ensure_project_writable_locked(pdir, "delivery reject")
        current = _find_delivery(pdir, delivery["delivery_id"])
        if current.get("status") != "submitted":
            raise _conflict(
                "DELIVERY_STATE_CONFLICT",
                "delivery %s is %r, expected submitted; refusing to reject it"
                % (delivery["delivery_id"], current.get("status")),
                {"delivery_id": delivery["delivery_id"],
                 "delivery_status": current.get("status")})
        rejected = copy.deepcopy(current)
        rejected["status"] = "rejected"
        rejected["verified_at"] = now
        rejected["verified_by"] = actor
        written = lib.write_json_versioned(
            lib.delivery_path(pdir, delivery["delivery_id"]), rejected,
            current.get("version"))
    retired_holder = None
    if was_review:
        with lib.lock(pdir, "task-{}".format(task_id),
                      timeout=lib.lock_timeout_of(config),
                      stale_seconds=lib.stale_lock_of(config)):
            current_task = lib.read_task(pdir, task_id)
            if current_task.get("status") == "review":
                merged = copy.deepcopy(current_task)
                # v1.11 handoff: a rejected delivery returns to the ready pool
                # without a holder; the author (or anyone) can re-claim at once.
                merged["status"] = "ready"
                claim_file = lib.claim_path(pdir, task_id)
                pending_claim = (lib.read_json(claim_file)
                                 if claim_file.is_file() else None)
                merged["claim"] = None
                lib.write_json_versioned(lib.task_path(pdir, task_id), merged,
                                         current_task.get("version"))
                if pending_claim is not None:
                    retired_holder = pending_claim.get("agent_id")
                    try:
                        lib.archive_claim(pdir, pending_claim, "rejected")
                    except Exception:
                        pass
                    try:
                        claim_file.unlink()
                    except OSError:
                        pass
    if retired_holder is not None:
        lib.update_agent_tasks(pdir, retired_holder, remove=task_id)
        lib.emit_event(pdir, project["project_id"], actor, ctx.client,
                       ctx.session_id, "task.released",
                       "released %s after rejection: back to the ready pool"
                       % task_id, task_id=task_id,
                       details={"reason": "rejected_handoff",
                                "holder": retired_holder},
                       config=config)
    lib.emit_event(pdir, project["project_id"], actor, ctx.client, ctx.session_id,
                   "delivery.rejected",
                   "rejected %s for %s: %s"
                   % (delivery["delivery_id"], task_id, reason),
                   task_id=task_id,
                   details={"delivery_id": delivery["delivery_id"],
                            "reason": reason},
                   config=config)
    data = {"delivery": written, "task_id": task_id, "task_status": "ready",
            "reason": reason}
    lines = ["rejected %s for %s" % (delivery["delivery_id"], task_id)]
    return lib.Result("validate_delivery.reject", project["project_id"], data,
                      lines)


def cmd_show(args, ctx):
    lib.require_home(ctx.home)
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    delivery = _find_delivery(pdir, args.delivery)
    data = {"delivery": delivery}
    lines = [
        "%s  %s  status=%s" % (delivery.get("delivery_id"),
                              delivery.get("task_id"),
                              delivery.get("status")),
        "summary: %s" % delivery.get("summary"),
        "artifacts: %d tests: %d acceptance: %d"
        % (len(delivery.get("artifacts") or []),
           len(delivery.get("tests") or []),
           len(delivery.get("acceptance") or [])),
        "checks: %s" % delivery.get("checks"),
        "verified_by=%s verified_at=%s"
        % (delivery.get("verified_by"), delivery.get("verified_at")),
    ]
    return lib.Result("validate_delivery.show", project["project_id"], data,
                      lines)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def add_subcommands(subparsers, top):
    check = lib.add_subcommand(subparsers, "check",
                               "static delivery checks (no writes)")
    check.add_argument("--file", required=True)
    check.set_defaults(handler=cmd_check)

    submit = lib.add_subcommand(subparsers, "submit",
                                "submit a delivery for a claimed task")
    submit.add_argument("--task", required=True)
    submit.add_argument("--file", required=True)
    submit.set_defaults(handler=cmd_submit)

    verify = lib.add_subcommand(subparsers, "verify",
                                "verify a submitted delivery")
    verify.add_argument("--delivery")
    verify.add_argument("--task")
    verify.add_argument("--by")
    verify.add_argument("--allow-self-verify", dest="allow_self_verify",
                        action="store_true")
    verify.add_argument("--dry-run", dest="dry_run", action="store_true")
    verify.set_defaults(handler=cmd_verify)

    reject = lib.add_subcommand(subparsers, "reject", "reject a delivery")
    reject.add_argument("--task", required=True)
    reject.add_argument("--reason", required=True)
    reject.set_defaults(handler=cmd_reject)

    show = lib.add_subcommand(subparsers, "show", "show one delivery")
    show.add_argument("--delivery", required=True)
    show.set_defaults(handler=cmd_show)


def _handler(args, ctx):
    handler = getattr(args, "handler", None)
    if handler is None:
        raise lib.SwarmError(
            "USAGE",
            "a subcommand is required: check|submit|verify|reject|show",
            lib.EXIT_USAGE)
    return handler(args, ctx)


def main(argv=None):
    return lib.run("validate_delivery", __doc__, add_subcommands, _handler, argv)


if __name__ == "__main__":
    sys.exit(main())
