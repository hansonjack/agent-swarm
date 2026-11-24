#!/usr/bin/env python3
"""Discover, create, join, link, update and enter swarm projects.

Commands
--------
enter    (--goal-text TEXT | --goal-file PATH | --goal-stdin)
         --agent ID [--client NAME] [--session ID] [--name NAME]
         [--capabilities a,b] [--max-concurrency N] [--wait-plan SECONDS]
         [--claim] [--lease SECONDS]
search   --goal-text TEXT | --goal-file PATH [--limit N]
create   --name NAME (--goal-file PATH | --goal-statement TEXT |
         --goal-text TEXT | --goal-stdin)
         [--slug SLUG] [--deliverables a,b] [--acceptance a,b]
         [--force-new] [--phase PHASE]
join     --agent ID --client NAME [--capabilities a,b] [--name NAME]
link     --to PROJECT_ID --relation related|supersedes|superseded_by --reason TEXT
update   [--status S] [--phase P] [--plan-version N] [--goal-file F]
         [--expect-version V] [--reason TEXT]
show
list
"""

from __future__ import annotations

import datetime
import json
import math
import os
import pathlib
import random
import secrets
import shutil
import sys
import time

# isolated-python shim: script dir is not on sys.path in AutoClaw's isolated mode
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import swarmlib as lib
import election as election_mod

REUSE_WINDOW_SECONDS = 120
RELATIONS = ("related", "supersedes", "superseded_by")

# A15 one-command entry tuning
ENTER_MKDIR_WAIT_SECONDS = 5.0
ENTER_POLL_SECONDS = 0.5
ENTER_CLAIM_ATTEMPTS = 3
ENTER_CANDIDATE_LIMIT = 5
GOAL_STATEMENT_MAX = 8000
PEER_STALE_SECONDS = 900  # peers silent for >15min are marked stale

# Review F-05: an O_EXCL creation marker in <home>/projects/.creating/ makes the
# mkdir -> PROJECT.json publish window recoverable, and F-08 caps the number of
# distinct claim failures echoed in one enter response.
ENTER_CREATION_MARKER_DIR = ".creating"
ENTER_CREATION_LEASE_SECONDS = 60.0
ENTER_CLAIM_ERRORS_MAX = 10

# A16 asynchronous entry / random pickup
ENTER_DEFAULT_POLL_SECONDS = 5.0
ENTER_HEARTBEAT_SECONDS = 60.0
ENTER_FOLLOW_MAX_SECONDS = 24 * 3600.0
PICK_STRATEGIES = ("score", "random", "explore")
JITTER_MAX_MS = 5000

FALLBACK_TEMPLATES = {
    "GOAL.md": """# Goal - {{PROJECT_NAME}}

- **Project:** `{{PROJECT_ID}}`
- **Phase:** {{PHASE}}
- **Created:** {{CREATED_AT}} by `{{CREATED_BY}}`

## End state

{{GOAL_STATEMENT}}

## Deliverables

{{DELIVERABLES}}

## Acceptance criteria

{{ACCEPTANCE_CRITERIA}}

## Constraints

{{CONSTRAINTS}}

## Risks

- Unknown risks are recorded here as they are discovered.

## Change policy

1. Record a decision in `decisions/` with evidence and affected tasks.
2. Bump `PROJECT.json:version` atomically through the scripts.
3. Emit a `project.updated` event with the reason.
""",
    "PLAN.md": """# Plan - {{PROJECT_NAME}}

Plan version: `1` (mirror of `PROJECT.json:plan_version`).

## Level 1 - Goal

{{GOAL_STATEMENT}}

## Level 2 - Capability modules

- research - evidence for choices
- design - protocol and interfaces
- implementation - real deliverables
- verification - independent acceptance

## Level 3 - Work packages

Created through `validate_task.py create`; never hand-written.

## Plan revisions

### v1 - {{CREATED_AT}}

- Initial plan created by `{{CREATED_BY}}`.
- Reason: project bootstrap.
""",
    "README.md": """# {{PROJECT_NAME}}

Shared swarm project `{{PROJECT_ID}}` (phase: {{PHASE}}).

Read `PROJECT.json`, `GOAL.md`, `PLAN.md` and `board/` before acting.
Write state only through the scripts so transitions stay atomic.
""",
    ".gitignore": """.lock/
*.tmp.*
.board-cache/
.DS_Store
""",
    "templates/DECISION_TEMPLATE.json": """{
  "decision_id": "D-___",
  "project_id": "{{PROJECT_ID}}",
  "title": "Short decision title",
  "status": "proposed",
  "proposed_by": "{{CREATED_BY}}",
  "proposed_at": "{{CREATED_AT}}",
  "options": [
    {"option": "Option A", "pros": ["..."], "cons": ["..."], "evidence": []},
    {"option": "Option B", "pros": ["..."], "cons": ["..."], "evidence": []}
  ],
  "decision": "",
  "rationale": "",
  "evidence": [],
  "dissent": [],
  "decided_by": null,
  "decided_at": null,
  "affected_tasks": [],
  "version": 1
}
""",
    "templates/HANDOFF_TEMPLATE.json": """{
  "handoff_id": "H-___",
  "project_id": "{{PROJECT_ID}}",
  "task_id": "T-___",
  "from_agent": "{{CREATED_BY}}",
  "to_agent": null,
  "created_at": "{{CREATED_AT}}",
  "completed_work": [],
  "artifact_paths": [],
  "verification": {"status": "partial", "notes": ""},
  "open_issues": [],
  "risks": [],
  "recommended_next_steps": [],
  "unverified_assumptions": [],
  "claim_fencing_token": "1-00000000",
  "version": 1
}
""",
    "templates/RESEARCH_TEMPLATE.md": """# Research - {{TASK_ID}}: {{TITLE}}

- **Task:** `{{TASK_ID}}`
- **Agent:** `{{AGENT_ID}}` ({{CLIENT}})
- **Date:** {{DATE}}

## Question

## Method

## Evidence

## Findings

## Options compared

## Conclusion and recommendation

## Limitations and follow-ups
""",
    "templates/TASK_TEMPLATE.json": """{
  "task_id": "T-___",
  "project_id": "{{PROJECT_ID}}",
  "parent_task_id": null,
  "title": "Short imperative title",
  "type": "research",
  "status": "proposed",
  "objective": "One paragraph: what result makes this task done.",
  "inputs": ["GOAL.md"],
  "outputs": ["artifacts/<file>"],
  "dependencies": [],
  "acceptance_criteria": ["Verifiable criterion 1", "Verifiable criterion 2"],
  "required_capabilities": ["research"],
  "estimated_cost": 3,
  "priority": 50,
  "risk_level": "low",
  "deadline": null,
  "benefit": 50,
  "discovery_reason": null,
  "dedup": null,
  "approval": null,
  "retry": {"count": 0, "max": 3},
  "supersedes": null,
  "notes": "",
  "tags": [],
  "claim": null,
  "result": null,
  "created_by": "{{CREATED_BY}}",
  "created_at": "{{CREATED_AT}}",
  "updated_at": "{{CREATED_AT}}",
  "version": 1
}
""",
    "templates/DELIVERY_TEMPLATE.json": """{
  "delivery_id": "DL-___",
  "project_id": "{{PROJECT_ID}}",
  "task_id": "T-___",
  "agent_id": "{{CREATED_BY}}",
  "status": "submitted",
  "summary": "What was delivered.",
  "artifacts": [{"path": "artifacts/example.md", "sha256": "<64 hex chars>", "bytes": 0}],
  "tests": [{"command": "python -m unittest discover -s tests", "exit_code": 0, "result_path": "tests/unit.out"}],
  "acceptance": [{"criterion": "Exact copy of one task acceptance_criteria entry", "passed": true, "evidence": "artifacts/example.md"}],
  "known_limits": [],
  "follow_ups": [],
  "checks": {"artifacts_exist": false, "hashes_match": false, "tests_passed": false, "acceptance_complete": false},
  "submitted_at": "{{CREATED_AT}}",
  "verified_at": null,
  "verified_by": null,
  "notes": "",
  "version": 1
}
""",
}

# Amendment A11: only GOAL/PLAN/README/.gitignore live at the project root; the
# document templates are copied under <project>/templates/ so no agent ever
# mistakes a template for a real decision/handoff/research record.
SCAFFOLD_MAP = [
    ("project/GOAL.md", "GOAL.md"),
    ("project/PLAN.md", "PLAN.md"),
    ("project/README.md", "README.md"),
    ("project/.gitignore", ".gitignore"),
    ("project/decisions/DECISION_TEMPLATE.json",
     "templates/DECISION_TEMPLATE.json"),
    ("project/handoffs/HANDOFF_TEMPLATE.json",
     "templates/HANDOFF_TEMPLATE.json"),
    ("project/research/RESEARCH_TEMPLATE.md",
     "templates/RESEARCH_TEMPLATE.md"),
    ("task/TASK_TEMPLATE.json", "templates/TASK_TEMPLATE.json"),
    ("delivery/DELIVERY_TEMPLATE.json", "templates/DELIVERY_TEMPLATE.json"),
]


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def _bullets(items, empty="(none)"):
    items = [str(item) for item in (items or []) if str(item).strip()]
    if not items:
        return "- %s" % empty
    return "\n".join("- %s" % item for item in items)


def _split_csv(value):
    if not value:
        return []
    return [item.strip() for item in str(value).split(",") if item.strip()]


def _dedupe(items):
    seen = set()
    out = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _read_goal_text(path):
    """Read a goal file as strict UTF-8 (BOM tolerated) or fail with exit 2.

    Review F-04: every command that takes ``--goal-file`` (enter/create/search/
    update) must read the same bytes; a non-UTF-8 file used to escape as an
    uncaught ``UnicodeDecodeError`` (exit 6) instead of a clear usage error.
    """
    goal_path = pathlib.Path(path)
    if not goal_path.is_file():
        raise lib.SwarmError("NOT_FOUND", "goal file not found: %s" % goal_path,
                             lib.EXIT_NOT_FOUND, {"path": str(goal_path)})
    try:
        return goal_path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise lib.SwarmError(
            "SEMANTIC_INVALID",
            "goal file %s is not valid UTF-8 (%s); save it as UTF-8 (a BOM is "
            "allowed)" % (goal_path, exc),
            lib.EXIT_USAGE,
            {"path": str(goal_path), "encoding": "utf-8", "error": str(exc)})
    except OSError as exc:
        raise lib.SwarmError(
            "INTERNAL", "cannot read goal file %s: %s" % (goal_path, exc),
            lib.EXIT_INTERNAL, {"path": str(goal_path)})


def _read_goal_file(path):
    """Accept a bare goal object or a document with a top-level ``goal``."""
    text = _read_goal_text(path)
    try:
        doc = json.loads(text)
    except ValueError:
        statement = text.strip()
        return {"statement": statement}
    if not isinstance(doc, dict):
        return {"statement": text.strip()}
    for key in ("goal", "project"):
        nested = doc.get(key)
        if isinstance(nested, dict) and nested.get("statement"):
            return nested
    return doc


def _read_stdin_text():
    try:
        return sys.stdin.read()
    except (OSError, ValueError):
        return ""


def _goal_from_args(args):
    goal = {}
    if getattr(args, "goal_file", None):
        goal = dict(_read_goal_file(args.goal_file))
    statement = (getattr(args, "goal_statement", None)
                 or getattr(args, "goal_text", None))
    if not statement and getattr(args, "goal_stdin", False):
        statement = _read_stdin_text()
    statement = (statement or goal.get("statement") or "").strip()
    if not statement:
        raise lib.SwarmError(
            "USAGE",
            "a non-empty goal is required: use --goal-statement, --goal-text, "
            "--goal-stdin or --goal-file with a non-empty statement",
            lib.EXIT_USAGE)
    goal["statement"] = statement
    if getattr(args, "deliverables", None):
        goal["deliverables"] = _dedupe(list(goal.get("deliverables") or [])
                                       + _split_csv(args.deliverables))
    if getattr(args, "acceptance", None):
        goal["acceptance_criteria"] = _dedupe(
            list(goal.get("acceptance_criteria") or []) + _split_csv(args.acceptance))
    return goal


def _read_enter_goal(args):
    """A15.2: goal text comes from exactly one of text/file/stdin.

    Review F-04: when ``--goal-file`` holds a JSON goal document (the exact file
    ``create``/``search``/``update`` accept), entry identity is that document's
    ``statement`` rather than the file's raw JSON bytes, so one goal file can no
    longer yield two different ``goal_key``/project ids. A plain-text file (the
    A15.1 "verbatim user message" case) is still used verbatim.
    """
    present = []
    if (getattr(args, "goal_text", None) or "").strip():
        present.append("text")
    if getattr(args, "goal_file", None):
        present.append("file")
    if getattr(args, "goal_stdin", False):
        present.append("stdin")
    if len(present) != 1:
        raise lib.SwarmError(
            "USAGE",
            "provide exactly one of --goal-text, --goal-file or --goal-stdin",
            lib.EXIT_USAGE)
    if present[0] == "file":
        goal = _read_goal_file(args.goal_file)
        raw = goal.get("statement") or ""
        if not str(raw).strip():
            raise lib.SwarmError(
                "SEMANTIC_INVALID",
                "goal file %s is a JSON goal document without a non-empty "
                "'statement'; pass --goal-text/--goal-stdin or add "
                "\"statement\" to the file" % args.goal_file,
                lib.EXIT_USAGE, {"path": args.goal_file})
    elif present[0] == "text":
        raw = args.goal_text
    else:
        raw = _read_stdin_text()
    raw = (raw or "").strip()
    if not lib.normalize_goal(raw):
        raise lib.SwarmError(
            "SEMANTIC_INVALID",
            "goal text is empty after normalization (NFKC/whitespace/punctuation)",
            lib.EXIT_USAGE)
    return raw


def _iter_projects(home):
    root = pathlib.Path(home) / "projects"
    if not root.is_dir():
        return
    for child in sorted(root.iterdir()):
        if child.is_dir() and lib.PROJECT_ID_RE.match(child.name):
            project_file = child / "PROJECT.json"
            if project_file.is_file():
                try:
                    yield lib.read_json(project_file)
                except lib.SwarmError:
                    continue


def _project_counts(pdir):
    tasks = lib.all_tasks(pdir)
    counts = lib.count_tasks_by_status(tasks)
    return {
        "open_tasks": sum(counts.get(status, 0) for status in
                          ("proposed", "ready", "claimed", "in_progress",
                           "review", "blocked", "failed", "needs_approval")),
        "blocked": counts.get("blocked", 0),
        "open_claims": len(lib.live_claims(pdir)),
    }


def _render(text, values):
    for key, value in values.items():
        text = text.replace("{{%s}}" % key, str(value))
    return text


def _template_values(project, goal):
    return {
        "PROJECT_ID": project["project_id"],
        "PROJECT_NAME": project["name"],
        "SLUG": lib.slugify(project["name"]),
        "CREATED_AT": project["created_at"],
        "CREATED_BY": project["created_by"],
        "GOAL_STATEMENT": goal.get("statement") or "",
        "DELIVERABLES": _bullets(goal.get("deliverables")),
        "ACCEPTANCE_CRITERIA": _bullets(goal.get("acceptance_criteria")),
        "CONSTRAINTS": _bullets(goal.get("constraints")),
        "PHASE": project["phase"],
        "TASK_ID": "T-___",
        "TITLE": "Short task title",
        "AGENT_ID": project["created_by"],
        "CLIENT": "other",
        "DATE": project["created_at"],
    }


def _template_source(source_rel, dest_rel):
    """Locate a template source; tolerate the A11 flattening of templates/."""
    candidates = [lib.TEMPLATES_DIR / source_rel]
    if dest_rel.startswith("templates/"):
        candidates.append(lib.TEMPLATES_DIR / pathlib.Path(dest_rel).name)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _scaffold_project(pdir, project, goal):
    """A11: root docs at the project root, document templates in templates/."""
    values = _template_values(project, goal)
    written = []
    for source_rel, dest_rel in SCAFFOLD_MAP:
        source = _template_source(source_rel, dest_rel)
        target = pathlib.Path(pdir) / dest_rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if source is not None:
            try:
                text = source.read_text(encoding="utf-8-sig")
            except UnicodeDecodeError:  # pragma: no cover - binary template
                shutil.copyfile(str(source), str(target))
            else:
                target.write_text(_render(text, values), encoding="utf-8",
                                  newline="\n")
        else:
            target.write_text(_render(FALLBACK_TEMPLATES[dest_rel], values),
                              encoding="utf-8", newline="\n")
        written.append(dest_rel.replace(os.sep, "/"))
    lib.ensure_project_dirs(pdir)
    return sorted(set(written))


def _build_project_doc(project_id, name, goal, phase, agent_id, config,
                       goal_key=None, openviking_enabled=False):
    now = lib.ts_str()
    lease_seconds = int(lib.config_get(config, "defaults.lease_seconds", 1800))
    budget = goal.get("budget") if isinstance(goal.get("budget"), dict) else {}
    project = {
        "project_id": project_id,
        "name": name[:80] if name else "swarm goal",
        "status": "active",
        "phase": phase,
        "created_at": now,
        "created_by": agent_id,
        "updated_at": now,
        "version": 1,
    }
    if goal_key:
        project["goal_key"] = goal_key
    project.update({
        "owner": agent_id,
        "plan_version": 1,
        "goal": {
            "statement": (goal.get("statement") or "")[:GOAL_STATEMENT_MAX],
            "outcomes": list(goal.get("outcomes") or []),
            "deliverables": list(goal.get("deliverables") or []),
            "acceptance_criteria": list(goal.get("acceptance_criteria") or []),
            "constraints": list(goal.get("constraints") or []),
            "risks": list(goal.get("risks") or []),
            "budget": {
                "max_tasks": int(budget.get("max_tasks",
                                           lib.config_get(config,
                                                          "budget.max_total_tasks",
                                                          500))),
                "max_agent_sessions": int(budget.get("max_agent_sessions", 10)),
            },
        },
        "policy": {
            "lease_seconds": lease_seconds,
            "require_verification": True,
            "require_independent_verification_for_high_risk": True,
            "high_impact_actions": ["deploy", "payment", "delete-data", "publish"],
            "allowed_clients": [],
            "election": election_mod.policy(config),
        },
        "links": [],
        "memory": {"openviking_enabled": bool(openviking_enabled)},
    })
    errors = lib.validate_doc("project", project)
    if errors:
        raise lib.SwarmError(
            "SCHEMA_INVALID",
            "generated PROJECT.json does not match schemas/project.schema.json: %s"
            % "; ".join(errors[:5]),
            lib.EXIT_USAGE, {"errors": errors})
    return project


def _find_reusable_project(home, name, goal, goal_text, deliverables):
    """Amendment A4 (review F-01 hardened): reuse only on a *proven* identity.

    The old condition was ``name_equal OR similarity >= 0.9`` and compared
    ``slugify(name)``; because every non-ASCII name slugified to ``"project"``,
    two unrelated Chinese projects looked "name-equal" and were silently merged
    within the 120s window. The condition is now:

    * ``name_equal``: exact equality of the normalized project names, or
    * ``goal_equal``: exact equality of the normalized goal statements.

    Plain textual similarity no longer reuses a project — a fuzzy match is
    reported by ``search``/``duplicates``, never silently joined. Archived
    projects are still never reused.
    """
    best = None
    now = lib.now_utc()
    normalized_name = lib.normalize_text(name)
    normalized_goal = lib.normalize_goal(goal_text)
    for project in _iter_projects(home):
        if project.get("status") == "archived":
            continue
        try:
            created = lib.parse_ts(project.get("created_at"))
        except ValueError:
            continue
        age = (now - created).total_seconds()
        if age < 0 or age > REUSE_WINDOW_SECONDS:
            continue
        goal_statement = (project.get("goal") or {}).get("statement") or ""
        name_equal = (bool(normalized_name)
                      and lib.normalize_text(project.get("name")) == normalized_name)
        goal_equal = (bool(normalized_goal)
                      and lib.normalize_goal(goal_statement) == normalized_goal)
        similarity = lib.text_similarity(goal_text, goal_statement)
        if not (name_equal or goal_equal):
            continue
        match = lib.goal_match_score(goal_text, deliverables, project)
        match["name_equal"] = bool(name_equal)
        match["goal_equal"] = bool(goal_equal)
        match["statement_similarity"] = round(similarity, 6)
        match["reused_because"] = "name" if name_equal else "goal"
        rank = (1 if name_equal else 0, similarity, match["score"])
        if best is None or rank > best[0]:
            best = (rank, match, project)
    if best is None:
        return None
    return best[2], best[1]


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #

def cmd_search(args, ctx):
    lib.require_home(ctx.home)
    goal_text = getattr(args, "goal_statement", None) or getattr(args, "goal_text", None)
    deliverables = []
    if getattr(args, "goal_file", None):
        goal = _read_goal_file(args.goal_file)
        goal_text = goal.get("statement") or goal_text
        deliverables = list(goal.get("deliverables") or [])
    if not (goal_text or "").strip():
        raise lib.SwarmError("USAGE", "provide --goal-text or --goal-file",
                             lib.EXIT_USAGE)
    limit = int(getattr(args, "limit", 10) or 10)
    candidates = []
    for project in _iter_projects(ctx.home):
        if project.get("status") == "archived":
            continue
        match = lib.goal_match_score(goal_text, deliverables, project)
        pdir = lib.project_dir(ctx.home, project["project_id"])
        counts = _project_counts(pdir)
        candidates.append({
            "project_id": project.get("project_id"),
            "name": project.get("name"),
            "status": project.get("status"),
            "phase": project.get("phase"),
            "score": match["score"],
            "matched_terms": match["matched_terms"],
            "text_similarity": match["text_similarity"],
            "keyword_overlap": match["keyword_overlap"],
            "deliverable_overlap": match["deliverable_overlap"],
            "open_tasks": counts["open_tasks"],
            "open_claims": counts["open_claims"],
            "last_event_at": lib.last_event_at(pdir),
        })
    candidates.sort(key=lambda item: (-item["score"], item["created_at"]
                                     if "created_at" in item else item["project_id"]))
    candidates = candidates[: max(1, limit)]
    data = {"goal_text": goal_text, "candidates": candidates}
    lines = ["%s  %.3f  %s [%s/%s] open=%d"
             % (c["project_id"], c["score"], c["name"], c["status"], c["phase"],
                c["open_tasks"]) for c in candidates]
    if not lines:
        lines = ["no projects found under %s" % ctx.home]
    return lib.Result("discover_project.search", ctx.project_id, data, lines)


def cmd_create(args, ctx):
    agent = ctx.require_agent()
    name = (getattr(args, "name", None) or "").strip()
    if not name:
        raise lib.SwarmError("USAGE", "--name is required", lib.EXIT_USAGE)
    phase = getattr(args, "phase", None) or "discovery"
    if phase not in lib.PROJECT_PHASES:
        raise lib.SwarmError("SEMANTIC_INVALID",
                             "invalid phase %r (allowed: %s)"
                             % (phase, ", ".join(lib.PROJECT_PHASES)),
                             lib.EXIT_USAGE, {"phase": phase})
    goal = _goal_from_args(args)
    goal_text = goal.get("statement") or ""
    deliverables = list(goal.get("deliverables") or [])
    home = lib.ensure_home(ctx.home)
    config = lib.load_config(home)
    lock_timeout = lib.lock_timeout_of(config)
    stale = lib.stale_lock_of(config)
    slug = lib.slugify(getattr(args, "slug", None) or name)

    with lib.lock(home, "home", timeout=lock_timeout, stale_seconds=stale):
        if not getattr(args, "force_new", False):
            reusable = _find_reusable_project(home, name, goal, goal_text,
                                              deliverables)
            if reusable is not None:
                project, match = reusable
                data = {
                    "action": "reused",
                    "project": project,
                    "project_dir": str(lib.project_dir(home,
                                                       project["project_id"])),
                    "match": match,
                }
                lines = ["reused project %s (%s) score=%.3f"
                         % (project["project_id"], project["name"],
                            match["score"])]
                return lib.Result("discover_project.create",
                                  project["project_id"], data, lines)

        project_id = None
        pdir = None
        for _ in range(20):
            candidate = lib.new_project_id(slug)
            candidate_dir = lib.project_dir(home, candidate)
            try:
                candidate_dir.mkdir(parents=True, exist_ok=False)
            except FileExistsError:
                continue
            project_id, pdir = candidate, candidate_dir
            break
        if project_id is None:
            raise lib.SwarmError("INTERNAL",
                                 "could not allocate a project id",
                                 lib.EXIT_INTERNAL)
        project = _build_project_doc(project_id, name, goal, phase, agent, config)
        with lib.lock(pdir, "project", timeout=lock_timeout, stale_seconds=stale):
            lib.write_json(lib.project_json_path(pdir), project)
            scaffolded = _scaffold_project(pdir, project, goal)

    try:
        lib.emit_event(pdir, project_id, agent, ctx.client, ctx.session_id,
                       "project.created",
                       "created project %s (%s)" % (project_id, name),
                       details={"name": name, "phase": phase, "slug": slug},
                       config=config)
    except lib.SwarmError:
        raise
    data = {
        "action": "created",
        "project": project,
        "project_dir": str(pdir),
        "scaffolded": scaffolded,
    }
    lines = ["created project %s at %s" % (project_id, pdir)]
    return lib.Result("discover_project.create", project_id, data, lines)


# --------------------------------------------------------------------------- #
# A15 one-command entry helpers
# --------------------------------------------------------------------------- #

def _enter_goal_doc(raw_text):
    return {
        "statement": raw_text[:GOAL_STATEMENT_MAX],
        "outcomes": [],
        "deliverables": [],
        "acceptance_criteria": [],
        "constraints": [],
        "risks": [],
    }


def _goal_payload(project):
    goal = project.get("goal") or {}
    return {
        "statement": goal.get("statement") or "",
        "outcomes": list(goal.get("outcomes") or []),
        "deliverables": list(goal.get("deliverables") or []),
        "acceptance_criteria": list(goal.get("acceptance_criteria") or []),
        "constraints": list(goal.get("constraints") or []),
        "risks": list(goal.get("risks") or []),
    }


def _validate_project_file(path):
    doc = lib.read_json(path)
    errors = lib.validate_doc("project", doc)
    if errors:
        raise lib.SwarmError(
            "SCHEMA_INVALID",
            "PROJECT.json is invalid: %s" % "; ".join(errors[:5]),
            lib.EXIT_USAGE, {"errors": errors, "path": str(path)})
    return doc


def _creation_marker_path(home, project_id):
    """Path of the O_EXCL creation marker for one deterministic project dir."""
    return (pathlib.Path(home) / "projects" / ENTER_CREATION_MARKER_DIR
            / ("%s.json" % project_id))


def _read_creation_marker(home, project_id):
    path = _creation_marker_path(home, project_id)
    if not path.is_file():
        return None
    try:
        marker = lib.read_json(path)
    except lib.SwarmError:
        return None
    return marker if isinstance(marker, dict) else None


def _creation_marker_is_live(marker):
    """True while the marker owner may still be publishing PROJECT.json."""
    try:
        created = lib.parse_ts(marker.get("created_at"))
    except (TypeError, ValueError):
        return False
    age = (lib.now_utc() - created).total_seconds()
    # A future timestamp (cross-machine clock skew) counts as freshly written.
    return age <= ENTER_CREATION_LEASE_SECONDS


def _acquire_creation_marker(home, project_id, agent):
    """Claim exclusive right to build ``projects/<project_id>`` (F-05)."""
    marker = {
        "project_id": project_id,
        "agent_id": agent,
        "created_at": lib.ts_str(),
        "token": secrets.token_hex(8),
    }
    try:
        lib.create_json_exclusive(_creation_marker_path(home, project_id), marker)
        return marker["token"]
    except FileExistsError:
        return None
    except OSError as exc:
        raise lib.SwarmError(
            "INTERNAL",
            "cannot create the project creation marker for %s: %s"
            % (project_id, exc),
            lib.EXIT_INTERNAL, {"project_id": project_id})


def _release_creation_marker(home, project_id, token):
    """Delete the marker only if it still belongs to *token* (never a successor)."""
    path = _creation_marker_path(home, project_id)
    try:
        marker = lib.read_json(path)
    except lib.SwarmError:
        return
    if not isinstance(marker, dict) or marker.get("token") != token:
        return
    try:
        path.unlink()
    except OSError:
        pass
    try:
        path.parent.rmdir()
    except OSError:
        pass


def _create_entered_project(pdir, project_id, goal_key, name, goal, agent,
                            config):
    """Publish PROJECT.json + scaffold for the marker owner (A15.2 step 2).

    ``pdir`` may already exist without a valid PROJECT.json: that is the poisoned
    state left by a creator that crashed between ``mkdir`` and the publish
    (review F-05). The creation marker guarantees exactly one process is here and
    ``write_json`` publishes atomically, so completing the creation is safe and
    self-healing instead of failing every later ``enter`` with PROJECT_DIR_RACE.
    """
    path = lib.project_json_path(pdir)
    created_dir = False
    try:
        pdir.mkdir(parents=False, exist_ok=False)
        created_dir = True
    except FileExistsError:
        created_dir = False
    try:
        if path.is_file():
            # An older-skill writer published while the marker was contended.
            return "joined", _validate_project_file(path), pdir
        project = _build_project_doc(project_id, name, goal, "discovery", agent,
                                     config, goal_key=goal_key,
                                     openviking_enabled=True)
        with lib.lock(pdir, "project",
                      timeout=lib.lock_timeout_of(config),
                      stale_seconds=lib.stale_lock_of(config)):
            if path.is_file():  # lost a genuine race despite the marker
                return "joined", _validate_project_file(path), pdir
            lib.write_json(path, project)
            _scaffold_project(pdir, project, goal)
        return "created", project, pdir
    except Exception:
        if created_dir and not path.is_file():
            shutil.rmtree(str(pdir), ignore_errors=True)
        raise


def _ensure_entered_project(home, project_id, goal_key, name, goal, agent,
                            config):
    """Atomically create or join the deterministic project (A15.2 step 2).

    Review F-05 hardening: an ``O_EXCL`` marker under ``projects/.creating/`` is
    written *before* ``mkdir``, so a crash between the mkdir and the PROJECT.json
    publish no longer poisons the deterministic project directory forever. A live
    creator is waited for; once its marker is stale, the next entrant completes
    the atomic publish itself.
    """
    pdir = lib.project_dir(home, project_id)
    path = lib.project_json_path(pdir)
    if path.is_file():
        return "joined", _validate_project_file(path), pdir
    token = _acquire_creation_marker(home, project_id, agent)
    if token is not None:
        try:
            return _create_entered_project(pdir, project_id, goal_key, name,
                                           goal, agent, config)
        finally:
            _release_creation_marker(home, project_id, token)
    # Another entrant owns creation: wait for it to publish (or its marker to go
    # stale, in which case this entrant takes over the publish).
    wait_seconds = ENTER_MKDIR_WAIT_SECONDS + ENTER_CREATION_LEASE_SECONDS
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if path.is_file():
            try:
                return "joined", _validate_project_file(path), pdir
            except lib.SwarmError:
                pass
        marker_path = _creation_marker_path(home, project_id)
        marker = _read_creation_marker(home, project_id)
        if marker is None and marker_path.is_file():
            # A corrupt/unreadable marker can only be a crash artifact (the file
            # is otherwise published atomically): drop it and retry instead of
            # waiting out the whole creation lease.
            try:
                marker_path.unlink()
            except OSError:
                pass
            continue
        if marker is None or not _creation_marker_is_live(marker):
            if marker is not None:
                _release_creation_marker(home, project_id,
                                         marker.get("token"))
            token = _acquire_creation_marker(home, project_id, agent)
            if token is not None:
                try:
                    return _create_entered_project(pdir, project_id, goal_key,
                                                   name, goal, agent, config)
                finally:
                    _release_creation_marker(home, project_id, token)
        time.sleep(0.1)
    raise lib.SwarmError(
        "PROJECT_DIR_RACE",
        "project directory %s exists but no valid PROJECT.json appeared within "
        "%ss" % (pdir, wait_seconds),
        lib.EXIT_CONFLICT,
        {"project_id": project_id, "project_dir": str(pdir),
         "waited_seconds": wait_seconds})


def _board_snapshot(pdir):
    tasks = lib.all_tasks(pdir)
    counts = lib.count_tasks_by_status(tasks)
    return tasks, {
        "tasks": len(tasks),
        "by_status": {status: count for status, count in counts.items() if count},
        "live_claims": len(lib.live_claims(pdir)),
    }


def _enter_candidates(pdir, project, agent_doc, config, limit=None):
    """Claimable tasks with the normal scoring model (A15.2 / A16.3)."""
    import claim_task as claim_mod

    tasks, _tasks_by_id = claim_mod._claimable_tasks(pdir, project, agent_doc)
    signals = lib.all_pheromone_signals(pdir)
    rows = []
    for task in tasks:
        score = lib.score_task(task, agent_doc, project, config, signals)
        rows.append({
            "task_id": task.get("task_id"),
            "title": task.get("title"),
            "type": task.get("type"),
            "status": task.get("status"),
            "priority": task.get("priority"),
            "risk_level": task.get("risk_level"),
            "estimated_cost": task.get("estimated_cost"),
            "required_capabilities": task.get("required_capabilities") or [],
            "capability_coverage": score["capability_coverage"],
            "pheromone_boost": score["pheromone_boost"],
            "final": score["final"],
            "exploration_pick": lib.is_exploration_candidate(
                task, score["components"]),
        })
    rows.sort(key=lambda row: (-row["final"], row["task_id"]))
    return rows[:max(1, int(limit or ENTER_CANDIDATE_LIMIT))]


def _enter_seed(agent_id, explicit=None):
    """A16.5: default seed = sha256(agent_id + UTC %Y%m%d%H%M)."""
    if explicit is not None:
        return int(explicit)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M")
    return int(lib.sha256_text("%s%s" % (agent_id, stamp))[:16], 16)


def _choose_candidate(rows, strategy, top_k, seed):
    """A16.3: score | seeded weighted random | exploration-preferring pick."""
    pool = rows[:max(1, min(int(top_k or ENTER_CANDIDATE_LIMIT), len(rows)))]
    if not pool:
        return None, []
    ids = [row["task_id"] for row in pool]
    if strategy == "random":
        rng = random.Random(int(seed))
        weights = [max(float(row.get("final") or 0.0), 0.05) for row in pool]
        target = rng.random() * sum(weights)
        chosen = pool[-1]
        cumulative = 0.0
        for row, weight in zip(pool, weights):
            cumulative += weight
            if target <= cumulative:
                chosen = row
                break
    elif strategy == "explore":
        preferred = [
            row for row in pool
            if row.get("exploration_pick")
            or float(row.get("capability_coverage") or 1.0) < 0.5
        ]
        chosen = preferred[0] if preferred else pool[0]
    else:
        chosen = pool[0]
    alternatives = [task_id for task_id in ids if task_id != chosen["task_id"]]
    return chosen, alternatives


def _pick_payload(strategy, seed, top_k, chosen, alternatives):
    return {
        "strategy": strategy,
        "seed": int(seed),
        "top_k": int(top_k),
        "chosen_task_id": chosen["task_id"] if chosen else None,
        "alternatives": list(alternatives),
    }


def _enter_jitter(seed, jitter_ms):
    limit_ms = min(max(int(jitter_ms or 0), 0), JITTER_MAX_MS)
    if limit_ms <= 0:
        return
    delay = random.Random(int(seed) ^ 0x5EED).uniform(0.0, limit_ms / 1000.0)
    if delay > 0:
        time.sleep(delay)


def _enter_lease_seconds(project, config, override=None):
    """Lease length for an enter claim, read from the *current* project doc."""
    policy = (project or {}).get("policy") or {}
    return int(override
               or policy.get("lease_seconds")
               or lib.config_get(config, "defaults.lease_seconds", 1800))


def _add_claim_errors(errors, entries):
    """Append claim failures with a hard cap and (task_id, code) dedupe.

    Review F-08: a long ``--follow`` loop retried one requested task every poll
    and appended a fresh failure each time (~17k rows, multi-megabyte response).
    The response now carries at most ``ENTER_CLAIM_ERRORS_MAX`` distinct rows.
    """
    if isinstance(entries, dict):
        entries = [entries]
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        key = (entry.get("task_id"), entry.get("code"))
        if any((existing.get("task_id"), existing.get("code")) == key
               for existing in errors):
            continue
        if len(errors) >= ENTER_CLAIM_ERRORS_MAX:
            return
        errors.append(entry)


def _enter_try_claim(pdir, project, agent, ctx, config, lease, strategy,
                     top_k, seed, jitter_ms):
    """Attempt up to 3 candidates; conflicts refresh and move on (A15.2/A16.3)."""
    import claim_task as claim_mod

    claimed = None
    errors = []
    chosen = None
    alternatives = []
    for _attempt in range(ENTER_CLAIM_ATTEMPTS):
        agent_doc = lib.read_agent(pdir, agent) or {
            "agent_id": agent, "capabilities": [], "max_concurrency": 1,
            "current_tasks": [],
        }
        rows = _enter_candidates(pdir, project, agent_doc, config,
                                 limit=max(ENTER_CANDIDATE_LIMIT, top_k))
        if not rows:
            break
        chosen, alternatives = _choose_candidate(rows, strategy, top_k, seed)
        if chosen is None:
            break
        _enter_jitter(seed, jitter_ms)
        target = chosen["task_id"]
        try:
            claim, _task = claim_mod._claim_task(
                pdir, project, target, agent, ctx.client, ctx.session_id,
                config, lease, takeover=False)
        except lib.SwarmError as exc:
            errors.append({"task_id": target, "code": exc.code,
                           "message": exc.message})
            if exc.code in ("BUDGET_EXCEEDED", "APPROVAL_REQUIRED",
                            "PERMISSION_DENIED", "TASK_NOT_FOUND"):
                break
            continue
        # P0-2 (audit): _claim_task records current_tasks inside the claim lock.
        lib.emit_event(
            pdir, project["project_id"], agent, ctx.client, ctx.session_id,
            "task.claimed",
            "claimed %s for %ss (fencing %s)"
            % (target, lease, claim["fencing_token"]), task_id=target,
            details={"fencing_token": claim["fencing_token"],
                     "lease_until": claim["lease_until"],
                     "claim_seq": claim["claim_seq"]},
            config=config)
        claimed = claim
        break
    return claimed, errors, _pick_payload(strategy, seed, top_k, chosen,
                                          alternatives)


def _enter_claim_requested(pdir, project, agent, ctx, config, lease,
                           requested_task, jitter_ms, seed, candidates):
    """A18.1: try the explicitly requested task, then report the failure."""
    import claim_task as claim_mod

    _enter_jitter(seed, jitter_ms)
    try:
        claim, _task = claim_mod._claim_task(
            pdir, project, requested_task, agent, ctx.client, ctx.session_id,
            config, lease, takeover=False)
    except lib.SwarmError as exc:
        return None, {"task_id": requested_task, "code": exc.code,
                      "message": exc.message}
    # P0-2 (audit): _claim_task records current_tasks inside the claim lock.
    lib.emit_event(
        pdir, project["project_id"], agent, ctx.client, ctx.session_id,
        "task.claimed",
        "claimed %s for %ss (fencing %s)"
        % (requested_task, lease, claim["fencing_token"]),
        task_id=requested_task,
        details={"fencing_token": claim["fencing_token"],
                 "lease_until": claim["lease_until"],
                 "claim_seq": claim["claim_seq"]}, config=config)
    alternatives = [row["task_id"] for row in candidates
                    if row["task_id"] != requested_task]
    pick_info = {"strategy": "requested", "seed": int(seed),
                 "top_k": len(candidates), "chosen_task_id": requested_task,
                 "alternatives": alternatives}
    return claim, pick_info


def _enter_takeover_ready(pdir):
    """A16.2: expired-lease tasks, reported only (never auto-takeover)."""
    now = lib.now_utc()
    ready = set()
    for claim in lib.live_claims(pdir):
        if lib.claim_is_expired(claim, now):
            task_id = claim.get("task_id")
            if task_id:
                ready.add(task_id)
    return sorted(ready)


def _enter_wait_status(pdir, board, candidates, claimed, claim_errors=None,
                       planning=None):
    """A16.2/A17.3 wait_status enum.

    claimed | timeout | no_tasks | all_claimed | blocked | claim_failed | planning
    """
    if claimed is not None:
        return "claimed"
    if claim_errors:
        return "claim_failed"
    if board.get("tasks", 0) == 0:
        if planning and planning.get("holder") and not planning.get("owner"):
            return "planning"
        return "no_tasks"
    if candidates:
        return "timeout"
    tasks = lib.all_tasks(pdir)
    live = lib.live_claims(pdir)
    held = {claim.get("task_id") for claim in live
            if not lib.claim_is_expired(claim)}
    if any(task.get("status") in ("claimed", "in_progress", "review")
           and task.get("task_id") in held for task in tasks):
        return "all_claimed"
    if any(task.get("status") in ("blocked", "needs_approval", "failed")
           for task in tasks):
        return "blocked"
    if any(task.get("status") == "ready" for task in tasks):
        return "blocked"
    if all(task.get("status") in ("completed", "cancelled", "superseded")
           for task in tasks):
        return "timeout"
    return "all_claimed"


def _enter_follow_heartbeat(pdir, project_id, agent, ctx, config):
    # P1-5 (audit): the event alone does not refresh agents/<id>.json:last_seen,
    # so an agent following the board for >agent_stale_seconds looked stale and
    # lost its client slot. update_agent_tasks bumps last_seen via update_agent;
    # the event below keeps its 60s heartbeat dedupe.
    lib.update_agent_tasks(pdir, agent)
    try:
        lib.emit_event(
            pdir, project_id, agent, ctx.client, ctx.session_id,
            "agent.heartbeat",
            "following the board for new work (%s)" % agent,
            details={"source": "enter-follow"}, config=config)
    except lib.SwarmError:
        pass


def _enter_peers(pdir, agent):
    now = lib.now_utc()
    peers = []
    for doc in lib.all_agents(pdir):
        if doc.get("agent_id") == agent:
            continue
        try:
            stale = (now - lib.parse_ts(doc.get("last_seen"))
                     ).total_seconds() > PEER_STALE_SECONDS
        except (ValueError, TypeError):
            stale = True
        peers.append({
            "agent_id": doc.get("agent_id"),
            "client": doc.get("client"),
            "capabilities": doc.get("capabilities") or [],
            "last_seen": doc.get("last_seen"),
            "current_tasks": doc.get("current_tasks") or [],
            "stale": stale,
        })
    peers.sort(key=lambda item: item["agent_id"] or "")
    return peers


def _enter_parallelism(pdir, tasks):
    """v1.16: how wide can this board actually run right now?

    The claim market only admits ``ready``/``needs_approval`` tasks, so the
    number that matters is not "how many tasks exist" but "how many are
    claimable at this instant". Two failure shapes make that number collapse:

      * ``promotable > 0`` — the tasks are unblocked but still sit in
        ``proposed``; the readiness sweep simply has not run yet.
      * ``bottlenecks`` non-empty — one task gates many downstream ones, so
        the graph is effectively a single-file queue and extra agents spin.

    Returning both lets the coordinator fix the *shape* instead of adding
    workers that have nothing to claim.
    """
    tasks_by_id = {task.get("task_id"): task for task in tasks
                   if task.get("task_id")}
    claimable = []
    promotable = []
    for task_id in sorted(tasks_by_id):
        task = tasks_by_id[task_id]
        status = task.get("status")
        if status in ("ready", "needs_approval") and task.get("claim") is None:
            claimable.append(task_id)
        elif status == "proposed" and (task.get("dependencies") or []):
            if task.get("risk_level") == "high":
                continue
            ok, _problems = lib.task_deps_satisfied(pdir, task, tasks_by_id)
            if ok:
                promotable.append(task_id)
    return {
        "claimable": claimable,
        "claimable_count": len(claimable),
        "promotable": promotable,
        "bottlenecks": lib.dependency_bottlenecks(tasks_by_id),
        "hint": ("可领任务=0 但有 promotable：先跑 swarm.py refresh-readiness "
                 "把已解除依赖的 proposed 提升为 ready；bottlenecks 非空说明"
                 "单点闸门（一个任务挡住多个下游），图退化成串行队列，应拆分"
                 "闸门任务或删除下游的假依赖，否则加多少 agent 都只能排队。")
        if (not claimable or lib.dependency_bottlenecks(tasks_by_id)) else None,
    }


def _enter_recent_events(pdir, limit=10):
    events = list(lib.iter_events(pdir))
    rows = [{
        "ts": event.get("ts"),
        "type": event.get("type"),
        "task_id": event.get("task_id"),
        "summary": event.get("summary"),
    } for event in events[-limit:]]
    rows.reverse()
    return rows


def _enter_idle_seconds(pdir):
    """A19: seconds since the last board event (idle silence, never negative)."""
    last = lib.last_event_at(pdir)
    if not last:
        return 0
    try:
        delta = (lib.now_utc() - lib.parse_ts(last)).total_seconds()
    except ValueError:
        return 0
    return max(0, int(round(delta)))


def _approval_nudge_text(active):
    """v1.4: the one-sentence reminder appended to ``nudge.text`` for a pending ask."""
    return ("已有待用户答复的审批 %s（由 %s 提问，tasks %s）：不要重复问用户，"
            "等它收集答复；用户答复后由 requester 运行 approval.py answer 记录"
            % (active.get("approval_id"), active.get("requester_agent"),
               "、".join(active.get("tasks") or [])))


def _enter_completed(home, pdir, project_id, agent, ctx, goal_key,
                     matched_by, matched_project_id, goal_similarity,
                     client_capacity, requested_task, strategy, seed, top_k,
                     name):
    """v1.2: a completed project short-circuits entry (no claim/plan/create).

    The agent registry heartbeat above is kept (so ``swarm.py agents`` still
    sees who showed up), but the response tells the client to end its session.
    """
    _, board = _board_snapshot(pdir)
    project = lib.load_project(home, project_id)
    completion = lib.completion_blockers(project, pdir)
    deadline = lib.deadline_state(project)
    # v1.4 approval gate: even a completed project reports the shared question
    # state, so an entering client never asks the user a duplicate question.
    approvals_state = lib.approval_state(pdir)
    approvals = {
        "active": approvals_state["active"],
        "pending": [{"task_id": row["task_id"], "status": row["status"],
                     "claimed_by": row.get("claimed_by"),
                     "claim_live": row.get("claim_live"),
                     "covered": row.get("covered"),
                     "approval_id": row.get("approval_id")}
                    for row in approvals_state["pending"]],
    }
    nudge = {
        "kind": "completed",
        "text": "项目已完成：不要创建/认领任务，结束并报告；需继续请用户显式 "
                "update --status active",
        "since_seconds": _enter_idle_seconds(pdir),
    }
    if approvals["active"] is not None:
        nudge["text"] += "\n" + _approval_nudge_text(approvals["active"])
    data = {
        "action": "completed",
        "home": str(home),
        "project_id": project_id,
        "goal_key": project.get("goal_key") or goal_key,
        "agent_id": agent,
        "client": ctx.client,
        # v1.3 先入后出: keep telling the client where it stands even when the
        # project is already completed (this branch short-circuits entry).
        "first_entrant": lib.first_entrant(project),
        "is_first_entrant": lib.is_first_entrant(project, agent),
        "needs_plan": False,
        "goal": _goal_payload(project),
        "peers": _enter_peers(pdir, agent),
        "board": board,
        "candidates": [],
        "claimed": None,
        "claim_errors": [],
        "recent_events": _enter_recent_events(pdir),
        "wait_status": "project_completed",
        "waited_seconds": 0.0,
        "poll_cycles": 0,
        "takeover_ready": [],
        "pick": _pick_payload(strategy, seed, top_k, None, []),
        "planning": lib.planning_payload(None, agent),
        "matched_by": matched_by,
        "matched_project_id": matched_project_id,
        "goal_similarity": round(float(goal_similarity), 6),
        "client_capacity": client_capacity,
        "requested_task_id": requested_task,
        "task_assignment": None,
        "deadline": deadline,
        "project_status": project.get("status"),
        "completion": completion,
        "stalled": False,
        "orphaned_claims": lib.orphaned_claims(pdir),
        "approvals": approvals,
        "nudge": nudge,
    }
    lines = [
        "completed project %s (%s)" % (project_id, name),
        "agent=%s client=%s needs_plan=False tasks=%d claims=%d "
        "wait_status=project_completed"
        % (agent, ctx.client, board["tasks"], board["live_claims"]),
        "project is completed: end the session and report; reopening requires "
        "update --status active",
        "nudge (completed): %s" % nudge["text"],
    ]
    return lib.Result("discover_project.enter", project_id, data, lines)


def _revive_aborted_project(home, pdir, project, agent, ctx, config):
    """重新分发同一 goal = 自动复活：终止项目在无任务/无 planner 时开新一轮。

    用户体验优先：quorum 失败是「这一局没成」，不是「这个 goal 永远封死」；
    用户修复环境后原样重发，应该直接开新一轮竞选（round+1），而不是被门禁
    挡住还要手动 --force。有任务/有 planner 的老项目仍走手动恢复（见门禁）。
    """
    with lib.lock(pdir, "project", timeout=lib.lock_timeout_of(config),
                  stale_seconds=lib.stale_lock_of(config)):
        current = lib.read_json(lib.project_json_path(pdir))
        if current.get("status") != "paused":
            return lib.load_project(home, current["project_id"])
        if election_mod.phase(current) != election_mod.PHASE_ABORTED:
            return lib.load_project(home, current["project_id"])
        updated = dict(current)
        updated["status"] = "active"
        updated.pop("paused_reason", None)
        # 选举相位复位为 none：否则 _enter_election_state 看到 aborted 不会开新一轮。
        # 旧轮（round 1 aborted）文件保留为历史；open_election 见 aborted 旧轮自动开 round 2。
        election_state = dict(updated.get("election") or {})
        election_state["phase"] = election_mod.PHASE_NONE
        updated["election"] = election_state
        written = lib.write_json_versioned(lib.project_json_path(pdir), updated,
                                           current.get("version"))
    lib.emit_event(pdir, written["project_id"], agent, ctx.client, ctx.session_id,
                   "project.updated",
                   "revived aborted project for re-dispatch (round will re-open)",
                   details={"reason": "redispatch",
                            "changes": {"status": {"from": "paused",
                                                   "to": "active"}}},
                   config=config)
    return lib.load_project(home, written["project_id"])


def _enter_blocked(home, pdir, project_id, agent, ctx, goal_key, name,
                   matched_by, matched_project_id, goal_similarity,
                   client_capacity, requested_task, strategy, seed, top_k,
                   reason):
    """项目已终止（人数不足 / planner 不可用）：不再创建/认领任务，让客户端收尾。

    实测：quorum_failed 后只剩一个客户端在场，它继续建了 9 个任务并执行完——
    终止必须对所有客户端生效，否则用户看到的是「说终止了其实还在烧」。
    """
    _, board = _board_snapshot(pdir)
    project = lib.load_project(home, project_id)
    nudge = {
        "kind": "aborted",
        "text": "项目已终止（%s）：不要创建/认领任务，结束并报告；"
                "需继续请用户显式 update --status active --force"
                % (reason or "election aborted"),
        "since_seconds": _enter_idle_seconds(pdir),
    }
    data = {
        "action": "paused",
        "home": str(home),
        "project_id": project_id,
        "goal_key": project.get("goal_key") or goal_key,
        "agent_id": agent,
        "client": ctx.client,
        "first_entrant": lib.first_entrant(project),
        "is_first_entrant": lib.is_first_entrant(project, agent),
        "needs_plan": False,
        "goal": _goal_payload(project),
        "peers": _enter_peers(pdir, agent),
        "board": board,
        "candidates": [],
        "claimed": None,
        "claim_errors": [],
        "recent_events": _enter_recent_events(pdir),
        "wait_status": "project_aborted",
        "abort_reason": project.get("paused_reason") or reason,
        "waited_seconds": 0.0,
        "poll_cycles": 0,
        "takeover_ready": [],
        "pick": _pick_payload(strategy, seed, top_k, None, []),
        "planning": lib.planning_payload(None, agent),
        "matched_by": matched_by,
        "matched_project_id": matched_project_id,
        "goal_similarity": round(float(goal_similarity), 6),
        "client_capacity": client_capacity,
        "requested_task_id": requested_task,
        "task_assignment": None,
        "deadline": lib.deadline_state(project),
        "project_status": project.get("status"),
        "stalled": False,
        "orphaned_claims": lib.orphaned_claims(pdir),
        "nudge": nudge,
    }
    lines = [
        "paused project %s (%s)" % (project_id, name),
        "agent=%s client=%s needs_plan=False wait_status=project_aborted" % (agent, ctx.client),
        "aborted: %s" % data["abort_reason"],
        "nudge (aborted): %s" % nudge["text"],
    ]
    return lib.Result("discover_project.enter", project_id, data, lines)


def _project_metrics(home, project):
    pdir = lib.project_dir(home, project["project_id"])
    tasks = lib.all_tasks(pdir)
    completed = sum(1 for task in tasks if task.get("status") == "completed")
    return {
        "tasks": len(tasks),
        "completed": completed,
        "agents": len(lib.all_agents(pdir)),
        "updated_at": project.get("updated_at") or "",
    }


def _similar_active_projects(home, raw_goal, config):
    """A17.2 candidates: exact text, shared product code, then similarity.

    v1.10: clients often describe the same product with different text (a short
    task line vs the full directory prompt). A shared 6-10 digit product code
    plus >=50% bigram containment is treated as the same project, so the swarm
    converges instead of creating a second empty project with another id.
    """
    try:
        threshold = float(lib.config_get(
            config, "defaults.goal_similarity_threshold", 0.92))
    except (TypeError, ValueError):
        threshold = 0.92
    normalized = lib.normalize_goal(raw_goal)
    new_codes = lib.goal_product_codes(raw_goal)
    matches = []
    for project in _iter_projects(home):
        if project.get("status") == "archived":
            continue
        statement = (project.get("goal") or {}).get("statement") or ""
        candidate_normalized = lib.normalize_goal(statement)
        exact = candidate_normalized == normalized
        similarity = 0.0
        method = None
        shared_codes = set()
        containment = 0.0
        if exact:
            similarity = 1.0
            method = "deterministic"
        else:
            if new_codes:
                shared_codes, containment = lib.goal_code_match(raw_goal,
                                                                statement)
                if shared_codes:
                    similarity = lib.goal_similarity(raw_goal, statement)
                    method = "goal_code"
            if method is None:
                if len(normalized) < 20:
                    continue
                similarity = lib.goal_similarity(raw_goal, statement)
                if similarity < threshold:
                    continue
                method = "goal_similarity"
        metrics = _project_metrics(home, project)
        matches.append({
            "project": project,
            "similarity": round(float(similarity), 6),
            "exact": bool(exact),
            "method": method,
            "shared_codes": sorted(shared_codes),
            "containment": round(float(containment), 6),
            "metrics": metrics,
        })
    method_rank = {"deterministic": 0, "goal_code": 1, "goal_similarity": 2}
    # Stable sorts: freshest first as the final tie-breaker, then the real rank.
    matches.sort(key=lambda item: item["metrics"].get("updated_at") or "",
                 reverse=True)
    matches.sort(key=lambda item: (0 if item["exact"] else 1,
                                   method_rank.get(item["method"], 3),
                                   -float(item["similarity"]),
                                   -item["metrics"]["tasks"],
                                   -item["metrics"]["agents"]))
    return matches


def _nearest_active_project_id(home, raw_goal):
    normalized = lib.normalize_goal(raw_goal)
    best_id = None
    best_similarity = -1.0
    best_updated = ""
    for project in _iter_projects(home):
        if project.get("status") == "archived":
            continue
        statement = (project.get("goal") or {}).get("statement") or ""
        similarity = (1.0 if lib.normalize_goal(statement) == normalized
                      else lib.goal_similarity(raw_goal, statement))
        updated = project.get("updated_at") or ""
        if (similarity > best_similarity
                or (similarity == best_similarity and updated > best_updated)):
            best_id = project.get("project_id")
            best_similarity = similarity
            best_updated = updated
    return best_id


def _enter_poll_interval(poll_arg, config):
    """A16.2: explicit --poll-interval wins; else the configured/default value."""
    if poll_arg is not None:
        return poll_arg
    try:
        configured = float(lib.config_get(
            config, "defaults.enter_poll_interval_seconds",
            ENTER_DEFAULT_POLL_SECONDS) or ENTER_DEFAULT_POLL_SECONDS)
    except (TypeError, ValueError):
        configured = ENTER_DEFAULT_POLL_SECONDS
    return max(ENTER_DEFAULT_POLL_SECONDS, configured)


def _parse_enter_options(args):
    """Validate the enter flags once and return them normalized (A15/A16/A18).

    Extracted from the former 486-line ``cmd_enter`` (review P2-4) without any
    behaviour change: each error keeps its code, message and exit status.
    """
    capabilities = _split_csv(getattr(args, "capabilities", None))
    if getattr(args, "claim", False) and not capabilities:
        raise lib.SwarmError(
            "CAPABILITIES_REQUIRED",
            "--claim requires a non-empty --capabilities list "
            "(capability matching would be meaningless)",
            lib.EXIT_USAGE)
    # P1-4 (audit): distinguish "flag not provided" from "--max-concurrency 1".
    # Defaulting to 1 here used to silently downgrade a re-entering agent's
    # capacity. None means "keep the existing value / use ensure_agent defaults".
    raw_max_concurrency = getattr(args, "max_concurrency", None)
    if raw_max_concurrency is None:
        max_concurrency = None
    else:
        try:
            max_concurrency = int(raw_max_concurrency)
        except (TypeError, ValueError):
            raise lib.SwarmError(
                "USAGE", "--max-concurrency must be an integer >= 1",
                lib.EXIT_USAGE)
        if max_concurrency < 1:
            raise lib.SwarmError("USAGE", "--max-concurrency must be >= 1",
                                 lib.EXIT_USAGE)
    try:
        wait_plan = float(getattr(args, "wait_plan", 0) or 0)
    except (TypeError, ValueError):
        raise lib.SwarmError("USAGE", "--wait-plan must be a number >= 0",
                             lib.EXIT_USAGE)
    if wait_plan < 0:
        raise lib.SwarmError("USAGE", "--wait-plan must be >= 0",
                             lib.EXIT_USAGE)
    lease_override = getattr(args, "lease", None)
    if lease_override is not None and int(lease_override) <= 0:
        raise lib.SwarmError("USAGE", "--lease must be a positive integer",
                             lib.EXIT_USAGE)
    try:
        follow = float(getattr(args, "follow", 0) or 0)
    except (TypeError, ValueError):
        raise lib.SwarmError("USAGE", "--follow must be a number >= 0",
                             lib.EXIT_USAGE)
    if follow < 0:
        raise lib.SwarmError("USAGE", "--follow must be >= 0", lib.EXIT_USAGE)
    follow = min(follow, ENTER_FOLLOW_MAX_SECONDS)
    poll_arg = getattr(args, "poll_interval", None)
    if poll_arg is not None:
        try:
            poll_arg = float(poll_arg)
        except (TypeError, ValueError):
            raise lib.SwarmError("USAGE", "--poll-interval must be > 0",
                                 lib.EXIT_USAGE)
        if poll_arg <= 0:
            raise lib.SwarmError("USAGE", "--poll-interval must be > 0",
                                 lib.EXIT_USAGE)
    strategy = getattr(args, "pick", None) or "score"
    if strategy not in PICK_STRATEGIES:
        raise lib.SwarmError("SEMANTIC_INVALID",
                             "invalid --pick %r (allowed: %s)"
                             % (strategy, ", ".join(PICK_STRATEGIES)),
                             lib.EXIT_USAGE, {"pick": strategy})
    try:
        raw_top_k = getattr(args, "top_k", ENTER_CANDIDATE_LIMIT)
        top_k = (ENTER_CANDIDATE_LIMIT if raw_top_k is None
                 else int(raw_top_k))
    except (TypeError, ValueError):
        raise lib.SwarmError("USAGE", "--top-k must be an integer >= 1",
                             lib.EXIT_USAGE)
    if top_k < 1:
        raise lib.SwarmError("USAGE", "--top-k must be >= 1", lib.EXIT_USAGE)
    try:
        jitter_ms = int(getattr(args, "jitter_ms", 0) or 0)
    except (TypeError, ValueError):
        raise lib.SwarmError("USAGE", "--jitter-ms must be an integer >= 0",
                             lib.EXIT_USAGE)
    if jitter_ms < 0:
        raise lib.SwarmError("USAGE", "--jitter-ms must be >= 0",
                             lib.EXIT_USAGE)
    jitter_ms = min(jitter_ms, JITTER_MAX_MS)
    # A18.1 roles and assigned-task mode
    role_arg = getattr(args, "role", None)
    parent_arg = getattr(args, "parent_agent", None)
    requested_task = getattr(args, "task", None)
    if parent_arg is not None and not lib.AGENT_ID_RE.match(parent_arg):
        raise lib.SwarmError(
            "SEMANTIC_INVALID",
            "--parent-agent must be a valid agent id (got %r)" % parent_arg,
            lib.EXIT_USAGE, {"parent_agent": parent_arg})
    if requested_task is not None:
        if not getattr(args, "claim", False):
            raise lib.SwarmError("USAGE", "--task requires --claim",
                                 lib.EXIT_USAGE)
        if not lib.TASK_ID_RE.match(requested_task):
            raise lib.SwarmError(
                "SEMANTIC_INVALID",
                "--task must be a task id (got %r)" % requested_task,
                lib.EXIT_USAGE, {"task": requested_task})
    return {
        "capabilities": capabilities,
        "max_concurrency": max_concurrency,
        "wait_plan": wait_plan,
        "lease_override": lease_override,
        "follow": follow,
        "poll_arg": poll_arg,
        "strategy": strategy,
        "top_k": top_k,
        "jitter_ms": jitter_ms,
        "role": role_arg,
        "parent_agent": parent_arg,
        "requested_task": requested_task,
        "no_election": bool(getattr(args, "no_election", False)),
    }


def _resolve_entry_project(home, raw_goal, goal_key, name, goal, agent, config):
    """A17.2: deterministic identity first, similarity fallback, then create."""
    det_id = lib.deterministic_project_id(raw_goal)
    det_dir = lib.project_dir(home, det_id)
    det_file = lib.project_json_path(det_dir)
    if det_file.is_file():
        project = _validate_project_file(det_file)
        if project.get("status") == "archived":
            reason = lib.archive_reason(det_dir)
            nearest = _nearest_active_project_id(home, raw_goal)
            raise lib.SwarmError(
                "PROJECT_ARCHIVED",
                "deterministic project %s is archived%s; enter the canonical "
                "project or restore it first"
                % (det_id, (" (%s)" % reason) if reason else ""),
                lib.EXIT_POLICY,
                {"project_id": det_id, "status": "archived", "reason": reason,
                 "nearest_project_id": nearest})
        return {"action": "joined", "project": project, "pdir": det_dir,
                "project_id": det_id, "matched_by": "deterministic",
                "matched_project_id": det_id, "goal_similarity": 1.0}
    matches = _similar_active_projects(home, raw_goal, config)
    if matches:
        best = matches[0]
        project = best["project"]
        return {"action": "joined", "project": project,
                "pdir": lib.project_dir(home, project["project_id"]),
                "project_id": project["project_id"],
                "matched_by": best.get("method") or "goal_similarity",
                "matched_project_id": project["project_id"],
                "goal_similarity": best["similarity"],
                "shared_codes": best.get("shared_codes") or [],
                "goal_containment": best.get("containment") or 0.0}
    action, project, pdir = _ensure_entered_project(
        home, det_id, goal_key, name, goal, agent, config)
    return {"action": action, "project": project, "pdir": pdir,
            "project_id": project["project_id"], "matched_by": "deterministic",
            "matched_project_id": project["project_id"], "goal_similarity": 1.0}


def _enter_claim_attempt(pdir, project, agent, ctx, config, lease_seconds,
                         requested_task, strategy, top_k, seed, jitter_ms,
                         candidates, claim_errors):
    """A15.2/A18.1: try the requested task first, else the scored candidate."""
    claimed = None
    pick_info = _pick_payload(strategy, seed, top_k, None, [])
    task_assignment = None
    if requested_task:
        requested_claim, info = _enter_claim_requested(
            pdir, project, agent, ctx, config, lease_seconds,
            requested_task, jitter_ms, seed, candidates)
        if requested_claim is not None:
            claimed = requested_claim
            pick_info = info
            task_assignment = "requested"
        else:
            _add_claim_errors(claim_errors, info)
            task_assignment = "fallback"
    if claimed is None and candidates:
        claimed, errors, pick_info = _enter_try_claim(
            pdir, project, agent, ctx, config, lease_seconds, strategy,
            top_k, seed, jitter_ms)
        _add_claim_errors(claim_errors, errors)
        if claimed is not None and requested_task:
            task_assignment = "fallback"
        tasks, board = _board_snapshot(pdir)
        if claimed is None and not claim_errors and board["tasks"] > 0:
            held = lib.live_claims(pdir)
            if held:
                _add_claim_errors(claim_errors, {
                    "task_id": held[0].get("task_id"),
                    "code": "CLAIM_TAKEN",
                    "message": "no claimable candidate remained; "
                               "candidate(s) are held by other agents",
                })
    return {"claimed": claimed, "pick_info": pick_info,
            "task_assignment": task_assignment}


def _enter_follow_loop(state):
    """A16.2 follow: poll the *fresh* board every round; never reuse a snapshot.

    Review F-07: the loop used to keep using the entry-time PROJECT.json snapshot
    for status/candidates/claiming, so a project completed with ``--force`` while
    an agent followed it (up to 24h) kept handing out claims. Each poll now
    re-reads PROJECT.json, stops on completed/archived, and passes the fresh
    document to candidate scoring and the claim path.
    Review F-08: claim failures go through ``_add_claim_errors`` (dedupe + cap).
    """
    deadline = state["follow_started"] + state["follow"]
    last_heartbeat = state["follow_started"]
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(state["poll_interval"], remaining))
        state["poll_cycles"] += 1
        if time.monotonic() - last_heartbeat >= ENTER_HEARTBEAT_SECONDS:
            _enter_follow_heartbeat(state["pdir"], state["project_id"],
                                    state["agent"], state["ctx"],
                                    state["config"])
            last_heartbeat = time.monotonic()
        fresh_project = lib.load_project(state["home"], state["project_id"])
        status = fresh_project.get("status")
        state["project"] = fresh_project
        if status in ("completed", "archived"):
            # F-07: a completed (or archived) project is terminal for this
            # follower: stop without claiming anything else.
            state["completed"] = status == "completed"
            break
        tasks, board = _board_snapshot(state["pdir"])
        election_state = _enter_election_state(
            state["home"], state["pdir"], fresh_project, state["agent"],
            state["ctx"], state["config"], board["tasks"])
        state["election"] = election_state
        if election_state.get("active"):
            state["needs_plan"] = bool(election_state.get("needs_plan"))
            state["planning_lease"] = election_state.get("lease")
            state["wait_status"] = election_state.get("wait_status")
            if election_state.get("needs_plan"):
                break
            # 竞选/投票期不能再傻等：必须先把控制权交回 agent，让它交 platform / 投票。
            # 实测：follow 循环里 needs_plan=False 且 claimed=None 时会 continue 到底
            # （最多 600s），agent 根本没机会执行 required_action=submit_platform，
            # 于是竞选 0 方案、到点终止。
            if state["wait_status"] in ("campaign", "voting"):
                break
            if state["claimed"] is None:
                continue
        if board["tasks"] > 0:
            lib.release_plan_lease(state["pdir"], state["agent"],
                                   state["config"])
            state["needs_plan"] = False
        elif state["effective_role"] != "worker":
            plan_lease, planning_owner = lib.acquire_plan_lease(
                state["pdir"], state["project_id"], state["agent"],
                state["ctx"].client, state["ctx"].session_id, state["config"])
            state["planning_lease"] = plan_lease
            state["needs_plan"] = planning_owner
            if planning_owner:
                break
        agent_doc = (lib.read_agent(state["pdir"], state["agent"])
                     or state["agent_doc"])
        state["agent_doc"] = agent_doc
        fresh = []
        if board["tasks"] > 0:
            fresh = _enter_candidates(
                state["pdir"], fresh_project, agent_doc, state["config"],
                limit=max(ENTER_CANDIDATE_LIMIT, state["top_k"]))
            state["candidates"] = fresh[:ENTER_CANDIDATE_LIMIT]
        if state["claimed"] is not None:
            break
        if not state["claim_enabled"] and fresh:
            # A16.5: follow without --claim is observe-only.
            break
        if not state["claim_enabled"]:
            continue
        lease_seconds = _enter_lease_seconds(fresh_project, state["config"],
                                             state["lease_override"])
        if state["requested_task"] and state["claimed"] is None:
            requested_claim, info = _enter_claim_requested(
                state["pdir"], fresh_project, state["agent"], state["ctx"],
                state["config"], lease_seconds, state["requested_task"],
                state["jitter_ms"], state["seed"], state["candidates"])
            if requested_claim is not None:
                state["claimed"] = requested_claim
                state["pick_info"] = info
                state["task_assignment"] = "requested"
                break
            _add_claim_errors(state["claim_errors"], info)
            state["task_assignment"] = "fallback"
        if fresh and state["claimed"] is None:
            claimed, errors, pick_info = _enter_try_claim(
                state["pdir"], fresh_project, state["agent"], state["ctx"],
                state["config"], lease_seconds, state["strategy"],
                state["top_k"], state["seed"], state["jitter_ms"])
            _add_claim_errors(state["claim_errors"], errors)
            state["claimed"] = claimed
            state["pick_info"] = pick_info
            if claimed is not None and state["requested_task"]:
                state["task_assignment"] = "fallback"
            tasks, board = _board_snapshot(state["pdir"])
            state["needs_plan"] = board["tasks"] == 0
            if claimed is not None:
                break
    return state



def _enter_election_state(home, pdir, project, agent, ctx, config, tasks_count):
    """Open/advance election and return entry-time election state.

    Returns ``{active, phase, needs_plan, lease, wait_status, error}``.
    ``active`` means the normal planning-lease/claim path must be skipped.
    """
    if not election_mod.enabled(config, project):
        return {"active": False, "phase": None}
    if project.get("status") != "active":
        return {"active": False, "phase": election_mod.phase(project)}
    phase = election_mod.phase(project)
    if phase in (None, election_mod.PHASE_NONE):
        if tasks_count == 0 and not project.get("planner"):
            try:
                election_mod.open_election(
                    pdir, project, agent, ctx.client, ctx.session_id, config)
            except lib.SwarmError as exc:
                return {"active": False, "phase": None, "error": exc}
        project = lib.load_project(home, project.get("project_id"))
        phase = election_mod.phase(project)
    if phase in (election_mod.PHASE_CAMPAIGN, election_mod.PHASE_VOTE,
                 election_mod.PHASE_SEALED, election_mod.PHASE_INTEGRATING):
        try:
            election_mod.tick(pdir, project, agent, ctx.client,
                              ctx.session_id, config)
        except lib.SwarmError as exc:
            return {"active": True, "phase": phase, "error": exc,
                    "wait_status": election_mod.wait_status(project)}
        project = lib.load_project(home, project.get("project_id"))
        phase = election_mod.phase(project)
        if phase in (election_mod.PHASE_CAMPAIGN, election_mod.PHASE_VOTE):
            return {"active": True, "phase": phase, "needs_plan": False,
                    "lease": None, "wait_status": election_mod.wait_status(project)}
        if phase in (election_mod.PHASE_SEALED, election_mod.PHASE_INTEGRATING):
            if project.get("planner") == agent:
                try:
                    lease, owner = lib.acquire_plan_lease(
                        pdir, project.get("project_id"), agent, ctx.client,
                        ctx.session_id, config)
                except lib.SwarmError as exc:
                    return {"active": True, "phase": phase, "error": exc,
                            "needs_plan": True, "lease": None,
                            "wait_status": election_mod.wait_status(project)}
                return {"active": True, "phase": phase, "needs_plan": bool(owner),
                        "lease": lease,
                        "wait_status": election_mod.wait_status(project)}
            return {"active": True, "phase": phase, "needs_plan": False,
                    "lease": None, "wait_status": election_mod.wait_status(project)}
    return {"active": False, "phase": phase or None}


def _auto_dispatch_on_enter(home, pdir, project_id, agent, ctx, raw_goal,
                            action, config):
    """v1.13.8: the first entrant auto-forwards the goal to other clients.

    This is what makes one typed `/agent-swarm <goal>` in DSH fan out to the
    configured clients without an extra manual `swarm.py launch`. It runs only
    for the agent that created the project, exactly once (O_EXCL marker), so
    clients that later enter the same project never fan out again.
    """
    if action != "created":
        return None
    try:
        from input import broker, launch_store, registry
    except ImportError:
        return {"status": "SKIPPED", "reason": "input layer not importable"}
    try:
        clients_cfg = registry.load_config(home)
    except Exception as exc:  # noqa: BLE001 - never fail the entry
        return {"status": "SKIPPED", "reason": "clients config: %s" % exc}
    # v1.13.10: the switch lives in the input clients config, not in the core
    # swarm config. Reading core config here silently ignored auto_dispatch=false
    # (and DSH opened ZCode/WorkBuddy even when the console did not select them).
    input_cfg = clients_cfg.get("input") or {}
    if input_cfg.get("auto_dispatch") is False:
        return None
    if str(os.environ.get("AGENT_SWARM_NO_AUTO_DISPATCH") or "").strip().lower() in (
            "1", "true", "yes", "on"):
        return {"status": "SKIPPED",
                "reason": "disabled by AGENT_SWARM_NO_AUTO_DISPATCH"}
    other_enabled = [cid for cid, cfg in (clients_cfg.get("clients") or {}).items()
                     if (cfg or {}).get("enabled") and cid != ctx.client]
    if not other_enabled:
        return {"status": "SKIPPED", "reason": "no other enabled clients"}
    configured_targets = input_cfg.get("auto_dispatch_targets")
    if isinstance(configured_targets, str):
        configured_targets = [item.strip() for item in configured_targets.split(",")
                              if item.strip()]
    if configured_targets:
        other_enabled = [cid for cid in other_enabled if cid in configured_targets]
        if not other_enabled:
            return {"status": "SKIPPED", "reason": "auto_dispatch_targets matched none"}
    marker = pdir / "board" / "auto-dispatch.json"
    try:
        fd = os.open(str(marker), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.close(fd)
    except FileExistsError:
        return {"status": "SKIPPED", "reason": "already auto-dispatched"}
    workdir = pathlib.Path(os.environ.get("AGENT_SWARM_WORKDIR")
                           or pathlib.Path.cwd())
    try:
        workdir = workdir.resolve()
    except OSError:
        workdir = pathlib.Path.cwd()
    goal_dir = home / "input" / "auto-goals"
    goal_dir.mkdir(parents=True, exist_ok=True)
    goal_path = goal_dir / ("%s.txt" % lib.goal_key(raw_goal))
    goal_path.write_text(raw_goal, encoding="utf-8")
    try:
        launch = launch_store.create_launch(
            home, goal_path, {"client": ctx.client, "agent": agent},
            project_id=project_id, working_directory=str(workdir))
        dispatched = broker.dispatch_launch(
            home, launch["launch_id"], clients_cfg, verify=False)
        result = {"status": "DISPATCHED", "launch_id": launch["launch_id"],
                  "working_directory": str(workdir),
                  "targets": list(dispatched.get("states") or {}),
                  "states": dict(dispatched.get("states") or {})}
    except Exception as exc:  # noqa: BLE001 - entry itself must still succeed
        result = {"status": "FAILED", "error": str(exc)[:300]}
    marker.write_text(json.dumps(result, ensure_ascii=False, indent=2),
                      encoding="utf-8")
    try:
        lib.emit_event(
            pdir, project_id, agent, ctx.client, ctx.session_id,
            "project.updated",
            "auto-dispatch goal to %s (launch %s)"
            % (",".join(other_enabled), result.get("launch_id", "-")),
            details={"auto_dispatch": result}, config=config)
    except lib.SwarmError:
        pass
    return result


def cmd_enter(args, ctx):
    """A15.2/A16.2/A16.3: one-command entry, async follow, random pickup."""
    agent = ctx.require_agent()
    raw_goal = _read_enter_goal(args)
    goal_key = lib.goal_key(raw_goal)
    name = (getattr(args, "name", None) or lib.derive_goal_name(raw_goal))[:80]
    options = _parse_enter_options(args)
    capabilities = options["capabilities"]
    strategy = options["strategy"]
    top_k = options["top_k"]
    jitter_ms = options["jitter_ms"]
    requested_task = options["requested_task"]
    seed = _enter_seed(agent, getattr(args, "seed", None))

    home = lib.ensure_home(ctx.home)
    config = lib.load_config(home)
    poll_interval = _enter_poll_interval(options["poll_arg"], config)
    follow = options["follow"]
    goal = _enter_goal_doc(raw_goal)
    entry = _resolve_entry_project(home, raw_goal, goal_key, name, goal, agent,
                                   config)
    action = entry["action"]
    project = entry["project"]
    pdir = entry["pdir"]
    project_id = entry["project_id"]
    matched_by = entry["matched_by"]
    matched_project_id = entry["matched_project_id"]
    goal_similarity = entry["goal_similarity"]

    if options.get("no_election"):
        if action != "created":
            existing_phase = election_mod.phase(project)
            if existing_phase not in (None, election_mod.PHASE_NONE,
                                      election_mod.PHASE_OFF):
                raise lib.SwarmError(
                    "ELECTION_IN_PROGRESS",
                    "--no-election cannot change an existing election; phase=%s"
                    % existing_phase, lib.EXIT_CONFLICT,
                    {"phase": existing_phase})
        else:
            policy = project.setdefault("policy", {})
            election_policy = policy.setdefault("election", {})
            election_policy["mode"] = "off"
            project = lib.write_json_versioned(
                lib.project_json_path(pdir), project, project.get("version"))

    if action == "created":
        lib.emit_event(pdir, project_id, agent, ctx.client, ctx.session_id,
                       "project.created",
                       "created project %s (%s)" % (project_id, name),
                       details={"name": name, "phase": project.get("phase"),
                                "goal_key": goal_key},
                       config=config)
    agent_doc, agent_created = lib.ensure_agent(
        pdir, project_id, agent, ctx.client, capabilities=capabilities or None,
        session_id=ctx.session_id, max_concurrency=options["max_concurrency"],
        config=config, role=options["role"],
        parent_agent=options["parent_agent"])
    effective_role = lib.agent_role(agent_doc)
    capacity_stats = lib.client_agent_stats(pdir, ctx.client, config)
    client_capacity = {
        "client": capacity_stats["client"],
        "capacity": capacity_stats["capacity"],
        "active_agents": capacity_stats["active"],
        "slots_free": capacity_stats["slots_free"],
    }
    if options["parent_agent"] and lib.read_agent(
            pdir, options["parent_agent"]) is None:
        parent_warning = ("parent agent %s is not registered in this project"
                          % options["parent_agent"])
    else:
        parent_warning = ""
    if agent_created:
        lib.emit_event(pdir, project_id, agent, ctx.client, ctx.session_id,
                       "agent.joined",
                       "joined as %s (%s)" % (agent, ctx.client),
                       details={"capabilities": agent_doc.get("capabilities") or [],
                                "max_concurrency":
                                    agent_doc.get("max_concurrency"),
                                # v1.15: the console verifies the client opened the
                                # same project directory as the launch.
                                "cwd": os.getcwd()},
                       config=config)
    else:
        lib.emit_event(pdir, project_id, agent, ctx.client, ctx.session_id,
                       "agent.heartbeat",
                       "re-entered as %s (%s)" % (agent, ctx.client),
                       details={"goal_key": goal_key,
                                "cwd": os.getcwd(),
                                "trace_id": getattr(ctx, "trace_id", "") or ""},
                       config=config)

    # v1.2: a completed project is terminal for clients: keep the heartbeat
    # above, but never plan, claim or create work; tell the client to end.
    fresh_project = lib.load_project(home, project_id)
    if fresh_project.get("status") == "completed":
        return _enter_completed(
            home, pdir, project_id, agent, ctx, goal_key, matched_by,
            matched_project_id, goal_similarity, client_capacity,
            requested_task, strategy, seed, top_k, name)
    # 终止项目对客户端是硬门禁：quorum_failed / planner 不可用之后不能再引到
    # 「领任务/建任务」——实测终止后仅剩的那个客户端继续建了 9 个任务并跑完。
    if (fresh_project.get("status") == "paused"
            and election_mod.phase(fresh_project) == election_mod.PHASE_ABORTED):
        if fresh_project.get("planner") or lib.all_tasks(pdir):
            # 已有产出（任务/planner）的老项目：终止是结论，恢复必须显式 --force。
            return _enter_blocked(
                home, pdir, project_id, agent, ctx, goal_key, name,
                matched_by, matched_project_id, goal_similarity,
                client_capacity, requested_task, strategy, seed, top_k,
                fresh_project.get("paused_reason") or "")
        # 空项目（纯竞选失败）：重新分发即复活，开新一轮选举。
        fresh_project = _revive_aborted_project(
            home, pdir, fresh_project, agent, ctx, config)
    # F-07: the board/planning/claim code below must not use the entry-time
    # project snapshot; re-resolve after the agent registration above.
    project = fresh_project

    tasks, board = _board_snapshot(pdir)
    election_entry = _enter_election_state(
        home, pdir, project, agent, ctx, config, board["tasks"])
    election_active = bool(election_entry.get("active"))
    election_wait = election_entry.get("wait_status")
    if election_entry.get("error") is not None:
        # Election advance errors (e.g. deadline seal conflict) must not hide
        # the entry; expose them in the normal payload instead.
        election_error = election_entry["error"]
    else:
        election_error = None
    project = lib.load_project(home, project_id)
    # A17.3: one planner per empty project. A18.1: workers never plan.
    # v1.12: during campaign/vote/integration the normal planning lease is
    # replaced by election state; only the elected planner may plan.
    planning_lease = None
    if election_active:
        planning_lease = election_entry.get("lease")
        needs_plan = bool(election_entry.get("needs_plan"))
        planning = lib.planning_payload(planning_lease, agent)
    elif board["tasks"] == 0 and effective_role != "worker":
        planning_lease, planning_owner = lib.acquire_plan_lease(
            pdir, project["project_id"], agent, ctx.client, ctx.session_id,
            config)
        needs_plan = planning_owner
        planning = lib.planning_payload(planning_lease, agent)
    else:
        if effective_role != "worker":
            lib.release_plan_lease(pdir, agent, config)
        planning_lease, planning_owner = lib.read_plan_lease(pdir), False
        needs_plan = False
        planning = lib.planning_payload(planning_lease, agent)
    if needs_plan and not election_active and options["wait_plan"] > 0:
        deadline = time.monotonic() + options["wait_plan"]
        while time.monotonic() < deadline:
            time.sleep(ENTER_POLL_SECONDS)
            tasks, board = _board_snapshot(pdir)
            if board["tasks"] > 0:
                lib.release_plan_lease(pdir, agent, config)
                needs_plan = False
                break
        if board["tasks"] == 0:
            needs_plan = planning_owner

    candidates = []
    if board["tasks"] > 0:
        agent_doc = lib.read_agent(pdir, agent) or agent_doc
        candidates = _enter_candidates(pdir, project, agent_doc, config,
                                       limit=max(ENTER_CANDIDATE_LIMIT, top_k))
        candidates = candidates[:ENTER_CANDIDATE_LIMIT]

    claimed = None
    claim_errors = []
    task_assignment = None
    pick_info = _pick_payload(strategy, seed, top_k, None, [])
    if getattr(args, "claim", False) and not election_active:
        lease_seconds = _enter_lease_seconds(project, config,
                                             options["lease_override"])
        batch = _enter_claim_attempt(
            pdir, project, agent, ctx, config, lease_seconds, requested_task,
            strategy, top_k, seed, jitter_ms, candidates, claim_errors)
        claimed = batch["claimed"]
        pick_info = batch["pick_info"]
        task_assignment = batch["task_assignment"]

    follow_started = time.monotonic()
    poll_cycles = 0
    if follow > 0:
        state = {
            "home": home, "pdir": pdir, "project": project,
            "project_id": project_id, "agent": agent, "agent_doc": agent_doc,
            "ctx": ctx, "config": config, "follow": follow,
            "poll_interval": poll_interval, "effective_role": effective_role,
            "claim_enabled": bool(getattr(args, "claim", False)),
            "requested_task": requested_task, "strategy": strategy,
            "top_k": top_k, "seed": seed, "jitter_ms": jitter_ms,
            "lease_override": options["lease_override"],
            "candidates": candidates, "claim_errors": claim_errors,
            "needs_plan": needs_plan, "claimed": claimed,
            "pick_info": pick_info, "task_assignment": task_assignment,
            "planning_lease": planning_lease, "follow_started": follow_started,
            "poll_cycles": 0, "completed": False,
        }
        state = _enter_follow_loop(state)
        candidates = state["candidates"]
        claim_errors = state["claim_errors"]
        needs_plan = state["needs_plan"]
        claimed = state["claimed"]
        pick_info = state["pick_info"]
        task_assignment = state["task_assignment"]
        planning_lease = state["planning_lease"]
        poll_cycles = state["poll_cycles"]
        project = state["project"]
    waited_seconds = (round(time.monotonic() - follow_started, 2)
                      if follow > 0 else 0.0)

    # F-07: completion can land while following (e.g. update --status completed
    # --force by another client). Stop and report it instead of the board
    # payload; a claim already held is still reported by the normal path below.
    fresh_project = lib.load_project(home, project_id)
    project = fresh_project
    if follow > 0 and claimed is None and project.get("status") == "completed":
        return _enter_completed(
            home, pdir, project_id, agent, ctx, goal_key, matched_by,
            matched_project_id, goal_similarity, client_capacity,
            requested_task, strategy, seed, top_k, name)

    # A17.4: an archived project is read-only. It can be archived while a client
    # follows it, so never touch its planning lease or tell the client to plan.
    archived_now = project.get("status") == "archived"
    tasks, board = _board_snapshot(pdir)
    if board["tasks"] > 0 and not archived_now:
        lib.release_plan_lease(pdir, agent, config)
        needs_plan = False
    lease_now = lib.read_plan_lease(pdir)
    if lease_now is not None and not lib.is_plan_lease_valid(lease_now):
        planning = {"owner": False, "holder": None,
                    "lease_until": lease_now.get("lease_until")}
    else:
        planning = lib.planning_payload(lease_now, agent)
    if board["tasks"] == 0:
        needs_plan = False if archived_now else bool(planning.get("owner"))
    agent_doc = lib.read_agent(pdir, agent) or agent_doc
    final_candidates = []
    if board["tasks"] > 0:
        final_candidates = _enter_candidates(
            pdir, project, agent_doc, config,
            limit=max(ENTER_CANDIDATE_LIMIT, top_k))[:ENTER_CANDIDATE_LIMIT]
    candidates = final_candidates
    wait_status = _enter_wait_status(pdir, board, candidates, claimed,
                                     claim_errors, planning)
    takeover_ready = _enter_takeover_ready(pdir)

    # v1.12: election can advance while the client follows. Re-read it once
    # before producing the response so wait_status/needs_plan never use a stale
    # campaign/vote snapshot.
    if election_active:
        try:
            election_now = _enter_election_state(
                home, pdir, project, agent, ctx, config, board["tasks"])
        except lib.SwarmError:
            election_now = {"active": election_active,
                            "phase": election_mod.phase(project),
                            "wait_status": election_mod.wait_status(project)}
        if election_now.get("active"):
            election_active = True
            election_wait = election_now.get("wait_status")
            needs_plan = bool(election_now.get("needs_plan"))
            planning_lease = election_now.get("lease")
            planning = lib.planning_payload(planning_lease, agent)
            if election_wait:
                wait_status = election_wait
        else:
            election_active = False
            election_wait = None

    project = lib.load_project(home, project_id)
    response_goal_key = project.get("goal_key") or goal_key
    deadline = lib.deadline_state(project)
    # v1.2: liveness + completion visibility for every enter response.
    completion = lib.completion_blockers(project, pdir)
    stalled = lib.project_is_stalled(
        project, pdir, config,
        open_task_count=sum(1 for task in tasks
                            if task.get("status") not in lib.TERMINAL_TASK_STATUSES))
    orphaned = lib.orphaned_claims(pdir)
    # v1.4 approval gate: expose active/pending so an entering client never asks
    # the user a question another client is already asking.
    approvals_state = lib.approval_state(pdir)
    approvals = {
        "active": approvals_state["active"],
        "pending": [{"task_id": row["task_id"], "status": row["status"],
                     "claimed_by": row.get("claimed_by"),
                     "claim_live": row.get("claim_live"),
                     "covered": row.get("covered"),
                     "approval_id": row.get("approval_id")}
                    for row in approvals_state["pending"]],
    }
    # v1.16 并行供给诊断（见下方 data["parallelism"]）。
    parallelism = _enter_parallelism(pdir, tasks)
    nudge = None
    if wait_status == "timeout":
        # A19: no claimable work and the board is quiet -> nudge the worker with
        # the copy for the current deadline tier (idle / delivery / final).
        nudge = lib.deadline_nudge(project)
        nudge["since_seconds"] = _enter_idle_seconds(pdir)
    if approvals["active"] is not None:
        approval_note = _approval_nudge_text(approvals["active"])
        if nudge is None:
            nudge = {"kind": "approval", "text": approval_note,
                     "since_seconds": _enter_idle_seconds(pdir)}
        else:
            nudge["text"] = nudge["text"] + "\n" + approval_note
    elif approvals["pending"]:
        # v1.5: approval gates are atomic tasks. Claim first, then ask the user.
        pending_rows = approvals["pending"]
        unclaimed = [row["task_id"] for row in pending_rows
                     if not row.get("claim_live")]
        mine = [row["task_id"] for row in pending_rows
                if row.get("claimed_by")]  # any owner is shown; caller compares
        text = ("有 %d 个待审批任务（%s）：先 claim 审批任务（原子归属），"
                "由 claim 者 approval.py ask，再问用户；同链路多个审批用 --also 合并"
                % (len(pending_rows), "、".join(row["task_id"]
                                                for row in pending_rows)))
        if unclaimed:
            text += "；其中未认领：%s" % "、".join(unclaimed)
        if nudge is None:
            nudge = {"kind": "approval", "text": text,
                     "since_seconds": _enter_idle_seconds(pdir)}
        else:
            nudge["text"] = nudge["text"] + "\n" + text
    data = {
        "action": action,
        "home": str(home),
        "project_id": project_id,
        "goal_key": response_goal_key,
        "agent_id": agent,
        "client": ctx.client,
        "needs_plan": needs_plan,
        "goal": _goal_payload(project),
        "peers": _enter_peers(pdir, agent),
        "board": board,
        "candidates": candidates,
        "claimed": claimed,
        "claim_errors": claim_errors,
        "recent_events": _enter_recent_events(pdir),
        "wait_status": wait_status,
        "waited_seconds": waited_seconds,
        "poll_cycles": poll_cycles,
        "takeover_ready": takeover_ready,
        "pick": pick_info,
        "planning": planning,
        "matched_by": matched_by,
        "matched_project_id": matched_project_id,
        "goal_similarity": round(float(goal_similarity), 6),
        "client_capacity": client_capacity,
        "requested_task_id": requested_task,
        "task_assignment": task_assignment,
        "deadline": deadline,
        "project_status": project.get("status"),
        "election": election_mod.status_payload(pdir, project, config),
        "election_error": (str(election_error) if election_error is not None else None),
        # v1.3 先入后出: the first entrant (immutable created_by) leaves last.
        "first_entrant": lib.first_entrant(project),
        "is_first_entrant": lib.is_first_entrant(project, agent),
        "completion": completion,
        "stalled": stalled,
        "orphaned_claims": orphaned,
        "approvals": approvals,
        # v1.16 并行供给诊断：任务板「可并行宽度」而不是任务总数决定并行度。
        # proposed 且依赖已满足的任务本应可领（缺少就绪刷新时它们永远躺着），
        # bottlenecks 指出单点闸门——一个任务挡住 N 个下游，图就退化成一字队列，
        # 再多 agent/上下文也只能串行。coordinator 必须据此解耦。
        "parallelism": parallelism,
    }
    if nudge is not None:
        data["nudge"] = nudge
    # 竞选期必须让调用方一眼看到「现在该做什么」：实测一次性 CLI（claude -p/pi -p 等）
    # 入群后直接去领任务，从没交 platform，结果到点 fallback 封盘、没有真实参选。
    # 这里把动作、命令、进度一起返回，agent 不用再翻 SKILL 猜。
    if wait_status == "campaign":
        elec_state = data.get("election") or {}
        submitted = [row.get("client") for row in (elec_state.get("platforms") or [])]
        data["required_action"] = {
            "action": "submit_platform",
            "why": ("竞选期只能交参选方案，不能领任务；法定人数按参选者"
                    "（已提交 platform 的客户端）计算，没交等于没参选"),
            "deadline": elec_state.get("campaign_deadline"),
            "submitted_clients": sorted({item for item in submitted if item}),
            "quorum": elec_state.get("quorum"),
            "expected_clients": elec_state.get("expected_clients") or [],
            "command": ("python scripts/swarm.py election platform --file platform-%s.json "
                        "--project %s --agent %s --client %s"
                        % (ctx.client or "<client>", project_id, agent, ctx.client or "<client>")),
            "template_hint": ("platform.json 需含 goal_refinement"
                              "(outcomes/deliverables/acceptance_criteria/constraints/risks)"
                              "、tasks(≤9 个原子任务草案)、rationale(≤300 字)；"
                              "样例见 templates/ 与 schemas/platform.schema.json"),
        }
    if wait_status == "voting":
        # 投票期同样要把控制权交回 agent：交完方案就退出的话，这一票永远不会投。
        elec_state = data.get("election") or {}
        voted = [row.get("voter_client") for row in (elec_state.get("ballots") or [])]
        candidates = [row.get("client") for row in (elec_state.get("platforms") or [])]
        data["required_action"] = {
            "action": "cast_vote",
            "why": "投票期：每个参选客户端必须投一票（可自投），并写明理由",
            "deadline": elec_state.get("vote_deadline"),
            "candidates": sorted({item for item in candidates if item}),
            "voted_clients": sorted({item for item in voted if item}),
            "command": ("python scripts/swarm.py election vote --for <client> "
                        "--reason \"<至少 %d 字，为什么选它>\" "
                        "--project %s --agent %s --client %s"
                        % (4, project_id, agent, ctx.client or "<client>")),
        }
    # v1.16 供给饿死必须变成强制动作，否则 agent 只把 bottlenecks 当"信息"读过去，
    # 继续 enter --follow 空转（实测就是这样：一堆 agent 在线、current_tasks=[]）。
    # 只有在「此刻无可领任务」时才强制，避免打断正在干活的人。
    if ((wait_status not in ("campaign", "voting"))
            and not claimed
            and parallelism.get("claimable_count") == 0
            and (parallelism.get("promotable") or parallelism.get("bottlenecks"))):
        top = (parallelism.get("bottlenecks") or [None])[0]
        data["required_action"] = {
            "action": "unchain_bottleneck",
            "why": ("此刻没有可领任务，并行度=0：任务要么仍停在 proposed"
                    "（依赖已满足却没人提升），要么被单点闸门挡住（一个任务"
                    "挡住 N 个下游，图退化成一字队列）。不修这个，spawn 再多 "
                    "agent 也只能排队。"),
            "claimable": parallelism.get("claimable") or [],
            "promotable": parallelism.get("promotable") or [],
            "bottleneck": top,
            "commands": {
                "refresh_readiness": ("python scripts/swarm.py refresh-readiness "
                                      "--project %s --json" % project_id),
                "inspect_gate": ("python scripts/validate_task.py show --task %s "
                                 "--project %s --json"
                                 % ((top or {}).get("task_id") or "<T-xxx>",
                                    project_id)),
                "unchain": ("python scripts/validate_task.py update --file "
                            "task-%s.json --project %s --json  # 删除下游的假依赖，"
                            "只保留真实数据/决策依赖"
                            % ((top or {}).get("task_id") or "<T-xxx>",
                               project_id)),
            },
            "rule": ("① 先跑 refresh_readiness；②若仍有瓶颈，判断闸门任务是否可拆："
                     "能拆就 split 成可并行的子任务；③不能拆时，逐条检查下游 "
                     "dependencies，删掉并非真实数据依赖的假依赖，让它们立刻可领。"),
        }
    lines = [
        "%s project %s (%s)" % (action, project_id, name),
        "agent=%s client=%s role=%s needs_plan=%s tasks=%d claims=%d "
        "wait_status=%s"
        % (agent, ctx.client, effective_role, needs_plan, board["tasks"],
           board["live_claims"], wait_status),
        "client capacity: %d/%d active (slots_free=%d)"
        % (client_capacity["active_agents"], client_capacity["capacity"],
           client_capacity["slots_free"]),
    ]
    if data.get("required_action"):
        action_name = data["required_action"].get("action")
        if action_name == "cast_vote":
            lines.append("required_action=cast_vote：先投一票并写理由，别去领任务")
        else:
            lines.append("required_action=submit_platform：先交 platform-%s.json，别去领任务"
                         % (ctx.client or "<client>"))
    if parent_warning:
        lines.append("warning: " + parent_warning)
    if matched_by == "goal_similarity":
        lines.append("matched existing goal via similarity=%.3f"
                     % goal_similarity)
    elif matched_by == "goal_code":
        lines.append("matched existing goal via shared product code "
                     "(same work, joined instead of creating a new project)")
    if claimed:
        lines.append("claimed %s (fencing %s) via pick=%s"
                     % (claimed.get("task_id"), claimed.get("fencing_token"),
                        strategy))
    if takeover_ready:
        lines.append("takeover_ready: %s" % ", ".join(takeover_ready))
    if planning.get("holder") and not planning.get("owner"):
        lines.append("planning lease held by %s until %s"
                     % (planning.get("holder"), planning.get("lease_until")))
    for error in claim_errors:
        lines.append("claim error %s: %s" % (error["code"], error["task_id"]))
    if needs_plan:
        lines.append("board is empty: decompose the goal, then re-run enter")
    if deadline["defined"]:
        lines.append("deadline: phase=%s remaining=%ss total=%s"
                     % (deadline["phase"], deadline["remaining_seconds"],
                        deadline["total_seconds"]
                        if deadline["total_seconds"] is not None else "?"))
    if nudge is not None:
        lines.append("nudge (%s, %ss idle): %s"
                     % (nudge["kind"], nudge["since_seconds"],
                        nudge["text"].splitlines()[0]))
    # v1.13.8: first entrant fans the user's goal out to the other configured
    # clients automatically; no separate manual launch step.
    try:
        auto_dispatch = _auto_dispatch_on_enter(
            home, pdir, project_id, agent, ctx, raw_goal, action, config)
    except Exception as exc:  # noqa: BLE001 - auto-dispatch must never block entry
        auto_dispatch = {"status": "FAILED", "error": str(exc)[:300]}
    if auto_dispatch:
        data["auto_dispatch"] = auto_dispatch
        lines.append("auto-dispatch: %s %s"
                     % (auto_dispatch.get("status"),
                        auto_dispatch.get("launch_id")
                        or auto_dispatch.get("reason") or ""))
    return lib.Result("discover_project.enter", project_id, data, lines)


def cmd_join(args, ctx):
    agent = ctx.require_agent()
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    config = ctx.config
    allowed = (project.get("policy") or {}).get("allowed_clients") or []
    if allowed and ctx.client not in allowed:
        raise lib.SwarmError("PERMISSION_DENIED",
                             "client %r is not allowed in project %s (allowed: %s)"
                             % (ctx.client, project["project_id"],
                                ", ".join(allowed)),
                             lib.EXIT_POLICY,
                             {"client": ctx.client, "allowed": allowed})
    capabilities = _split_csv(getattr(args, "capabilities", None))
    doc, created = lib.ensure_agent(
        pdir, project["project_id"], agent, ctx.client,
        capabilities=capabilities, name=getattr(args, "name", None),
        session_id=ctx.session_id, config=config,
        role=getattr(args, "role", None),
        parent_agent=getattr(args, "parent_agent", None))
    if created:
        lib.emit_event(pdir, project["project_id"], agent, ctx.client,
                       ctx.session_id, "agent.joined",
                       "joined as %s (%s)" % (agent, ctx.client),
                       details={"capabilities": doc.get("capabilities") or []},
                       config=config)
    data = {"agent": doc, "joined": bool(created),
            "project_id": project["project_id"]}
    lines = ["%s %s as %s (%s)"
             % ("joined" if created else "refreshed", project["project_id"],
                agent, ctx.client)]
    return lib.Result("discover_project.join", project["project_id"], data, lines)


def cmd_link(args, ctx):
    agent = ctx.require_agent()
    project = ctx.load_project_doc(validate=True)
    pdir = ctx.pdir()
    config = ctx.config
    target_id = getattr(args, "to", None)
    relation = getattr(args, "relation", None)
    reason = (getattr(args, "reason", None) or "").strip()
    if not target_id:
        raise lib.SwarmError("USAGE", "--to PROJECT_ID is required", lib.EXIT_USAGE)
    if relation not in RELATIONS:
        raise lib.SwarmError("SEMANTIC_INVALID",
                             "invalid relation %r (allowed: %s)"
                             % (relation, ", ".join(RELATIONS)),
                             lib.EXIT_USAGE, {"relation": relation})
    if target_id == project["project_id"]:
        raise lib.SwarmError("SEMANTIC_INVALID", "cannot link a project to itself",
                             lib.EXIT_USAGE)
    lib.load_project(ctx.home, target_id)
    target_project = lib.load_project(ctx.home, target_id)
    lib.ensure_project_active(target_project,
                              lib.project_dir(ctx.home, target_id))
    link = {
        "project_id": target_id,
        "relation": relation,
        "reason": reason,
        "created_at": lib.ts_str(),
        "created_by": agent,
    }
    with lib.lock(pdir, "project", timeout=lib.lock_timeout_of(config),
                  stale_seconds=lib.stale_lock_of(config)):
        current = lib.read_json(lib.project_json_path(pdir))
        updated = dict(current)
        updated["links"] = list(current.get("links") or []) + [link]
        written = lib.write_json_versioned(lib.project_json_path(pdir), updated,
                                           current.get("version"))
    lib.emit_event(pdir, project["project_id"], agent, ctx.client, ctx.session_id,
                   "project.linked",
                   "linked %s -> %s (%s)" % (project["project_id"], target_id,
                                             relation),
                   details=link, config=config)
    data = {"project": written, "link": link}
    lines = ["linked %s -> %s (%s)" % (project["project_id"], target_id, relation)]
    return lib.Result("discover_project.link", project["project_id"], data, lines)


def cmd_update(args, ctx):
    """CAS update of project status/phase/plan_version (A4) and goal (A15.3).

    A19: ``--deadline ISO`` writes ``policy.deadline_at`` (optional; the three
    deadline tiers are computed from it by ``swarmlib.deadline_state``).
    """
    agent = ctx.require_agent()
    project = ctx.load_project_doc(validate=True)
    pdir = ctx.pdir()
    config = ctx.config
    reason = (getattr(args, "reason", None) or "").strip()
    status = getattr(args, "status", None)
    phase = getattr(args, "phase", None)
    plan_version = getattr(args, "plan_version", None)
    goal_file = getattr(args, "goal_file", None)
    deadline = getattr(args, "deadline", None)
    force = bool(getattr(args, "force", False))
    if deadline is not None:
        lib.validate_deadline(deadline)
    new_goal = None
    if goal_file:
        election_phase = election_mod.phase(project)
        if election_phase in (election_mod.PHASE_CAMPAIGN,
                              election_mod.PHASE_VOTE):
            raise lib.SwarmError(
                "ELECTION_IN_PROGRESS",
                "goal updates are frozen during election phase %s" % election_phase,
                lib.EXIT_CONFLICT, {"phase": election_phase})
        if (election_phase == election_mod.PHASE_INTEGRATING
                and project.get("planner") != agent):
            raise lib.SwarmError(
                "PLANNER_LEASE_MISMATCH",
                "only the elected planner may update the goal during integration",
                lib.EXIT_CONFLICT,
                {"planner": project.get("planner"), "agent": agent})
        new_goal = _read_goal_file(goal_file)
        goal_errors = lib.validate_pointer("project", "/definitions/goal",
                                           new_goal)
        if goal_errors:
            raise lib.SwarmError(
                "SCHEMA_INVALID",
                "goal file does not match schemas/project.schema.json "
                "definitions.goal: %s" % "; ".join(goal_errors[:5]),
                lib.EXIT_USAGE, {"errors": goal_errors})
    if (status is not None or phase is not None or plan_version is not None):
        if not reason:
            raise lib.SwarmError(
                "USAGE",
                "--reason is required when changing --status/--phase/"
                "--plan-version (A4); it is optional for --goal-file (A15.3)",
                lib.EXIT_USAGE)
    if (status is None and phase is None and plan_version is None
            and new_goal is None and deadline is None):
        raise lib.SwarmError(
            "USAGE",
            "at least one of --status, --phase, --plan-version, --goal-file, "
            "--deadline is required",
            lib.EXIT_USAGE)
    if status is not None and status not in lib.PROJECT_STATUSES:
        raise lib.SwarmError("SEMANTIC_INVALID",
                             "invalid status %r (allowed: %s)"
                             % (status, ", ".join(lib.PROJECT_STATUSES)),
                             lib.EXIT_USAGE, {"status": status})
    if phase is not None and phase not in lib.PROJECT_PHASES:
        raise lib.SwarmError("SEMANTIC_INVALID",
                             "invalid phase %r (allowed: %s)"
                             % (phase, ", ".join(lib.PROJECT_PHASES)),
                             lib.EXIT_USAGE, {"phase": phase})
    if plan_version is not None and int(plan_version) < 1:
        raise lib.SwarmError("SEMANTIC_INVALID",
                             "--plan-version must be >= 1", lib.EXIT_USAGE)

    with lib.lock(pdir, "project", timeout=lib.lock_timeout_of(config),
                  stale_seconds=lib.stale_lock_of(config)):
        current = lib.read_json(lib.project_json_path(pdir))
        expected = getattr(args, "expect_version", None)
        if expected is None:
            expected = current.get("version")
        elif int(expected) != current.get("version"):
            raise lib.SwarmError(
                "VERSION_CONFLICT",
                "version conflict on PROJECT.json: expected %s, found %s"
                % (expected, current.get("version")),
                lib.EXIT_CONFLICT,
                {"expected": int(expected), "actual": current.get("version")})
        # v1.2: completing a project requires an empty board. ``--force``
        # bypasses the gate but the bypass is recorded in project.completed.
        completion_snapshot = None
        if status == "completed" and current.get("status") != "completed":
            completion_snapshot = lib.completion_blockers(current, pdir)
            if not completion_snapshot["ready"] and not force:
                counts = completion_snapshot["counts"]
                raise lib.SwarmError(
                    "PROJECT_NOT_COMPLETE",
                    "project %s cannot be marked completed: %d open task(s), "
                    "%d live claim(s), %d pending delivery(ies); finish or "
                    "cancel them first (or pass --force --reason to override)"
                    % (current.get("project_id"), counts["open_tasks"],
                       counts["live_claims"], counts["pending_deliveries"]),
                    lib.EXIT_USAGE,
                    {"project_id": current.get("project_id"),
                     "status": current.get("status"),
                     "blockers": completion_snapshot["blockers"],
                     "categories": completion_snapshot["categories"],
                     "counts": completion_snapshot["counts"],
                     "forced": False})
        updated = dict(current)
        changes = {}
        # 终止（aborted）项目不能被普通 update 静默重新激活：quorum 失败/planner
        # 不可用是结论，恢复必须显式 --force（并把选举阶段复位，否则 enter 一直被挡）。
        resume_from_abort = False
        if (status == "active" and current.get("status") == "paused"
                and election_mod.phase(current) == election_mod.PHASE_ABORTED):
            if not force:
                raise lib.SwarmError(
                    "PROJECT_ABORTED",
                    "project was aborted by election (%s); resume explicitly with "
                    "update --status active --force"
                    % (current.get("paused_reason") or "quorum failed"),
                    lib.EXIT_CONFLICT, {"phase": election_mod.PHASE_ABORTED})
            resume_from_abort = True
            election_state = dict(updated.get("election") or {})
            election_state["phase"] = election_mod.PHASE_OFF
            election_state["resumed_at"] = lib.ts_str(lib.now_utc())
            updated["election"] = election_state
            updated.pop("paused_reason", None)
        if status is not None and status != current.get("status"):
            updated["status"] = status
            changes["status"] = {"from": current.get("status"), "to": status}
        if phase is not None and phase != current.get("phase"):
            updated["phase"] = phase
            changes["phase"] = {"from": current.get("phase"), "to": phase}
        if plan_version is not None and int(plan_version) != current.get("plan_version"):
            updated["plan_version"] = int(plan_version)
            changes["plan_version"] = {"from": current.get("plan_version"),
                                       "to": int(plan_version)}
        if new_goal is not None:
            old_goal = current.get("goal") or {}
            if old_goal != new_goal:
                updated["goal"] = new_goal
                changes["goal"] = {"from": old_goal.get("statement"),
                                   "to": new_goal.get("statement")}
        if deadline is not None:
            policy = dict(current.get("policy") or {})
            old_deadline = policy.get(lib.DEADLINE_POLICY_FIELD)
            if old_deadline != deadline:
                policy[lib.DEADLINE_POLICY_FIELD] = deadline
                updated["policy"] = policy
                changes["deadline_at"] = {"from": old_deadline, "to": deadline}
        written = lib.write_json_versioned(lib.project_json_path(pdir), updated,
                                           current.get("version"))

    details = {"reason": reason, "changes": changes,
               "changed": sorted(changes)}
    lib.emit_event(pdir, project["project_id"], agent, ctx.client, ctx.session_id,
                   "project.updated",
                   "updated %s: %s (%s)"
                   % (project["project_id"],
                      ", ".join(sorted(changes)) or "no-op", reason),
                   details=details, config=config)
    if "phase" in changes:
        lib.emit_event(pdir, project["project_id"], agent, ctx.client,
                       ctx.session_id, "project.phase_changed",
                       "phase %s -> %s" % (changes["phase"]["from"],
                                           changes["phase"]["to"]),
                       details={"from": changes["phase"]["from"],
                                "to": changes["phase"]["to"], "reason": reason},
                       config=config)
    if changes.get("status", {}).get("to") == "completed":
        completed_details = {"reason": reason}
        if completion_snapshot is not None:
            completed_details["blockers"] = completion_snapshot["blockers"]
            completed_details["blocker_counts"] = completion_snapshot["counts"]
        if completion_snapshot is not None and force:
            completed_details["forced"] = True
        lib.emit_event(pdir, project["project_id"], agent, ctx.client,
                       ctx.session_id, "project.completed",
                       "project %s completed%s"
                       % (project["project_id"],
                          " (forced)" if completed_details.get("forced") else ""),
                       details=completed_details, config=config)
    data = {"project": written, "changes": changes, "reason": reason,
            "changed": sorted(changes),
            "completion": completion_snapshot,
            "forced": bool(completion_snapshot is not None and force)}
    lines = ["updated %s: %s" % (project["project_id"],
                                 ", ".join(sorted(changes)) or "no-op")]
    return lib.Result("discover_project.update", project["project_id"], data, lines)


def cmd_show(args, ctx):
    lib.require_home(ctx.home)
    project = ctx.load_project_doc(validate=True)
    pdir = ctx.pdir()
    summary = lib.project_summary(pdir)
    data = {"project": project, "summary": summary}
    lines = [
        "%s  %s" % (project["project_id"], project.get("name")),
        "status=%s phase=%s version=%s owner=%s"
        % (project.get("status"), project.get("phase"), project.get("version"),
           project.get("owner")),
        "goal: %s" % (project.get("goal") or {}).get("statement"),
        "tasks=%d open=%d blocked=%d claims=%d agents=%d deliveries=%d"
        % (summary["tasks"], summary["open_tasks"], summary["blocked"],
           summary["open_claims"], summary["agents"], summary["deliveries"]),
        "last_event_at=%s" % (summary["last_event_at"] or "none"),
    ]
    return lib.Result("discover_project.show", project["project_id"], data, lines)


def cmd_list(args, ctx):
    lib.require_home(ctx.home)
    rows = []
    for project in _iter_projects(ctx.home):
        pdir = lib.project_dir(ctx.home, project["project_id"])
        counts = _project_counts(pdir)
        rows.append({
            "project_id": project.get("project_id"),
            "name": project.get("name"),
            "status": project.get("status"),
            "phase": project.get("phase"),
            "owner": project.get("owner"),
            "updated_at": project.get("updated_at"),
            "open_tasks": counts["open_tasks"],
            "blocked": counts["blocked"],
            "open_claims": counts["open_claims"],
        })
    data = {"home": str(ctx.home), "projects": rows}
    lines = ["%s  %s  [%s/%s] open=%d"
             % (row["project_id"], row["name"], row["status"], row["phase"],
                row["open_tasks"]) for row in rows]
    if not lines:
        lines = ["no projects under %s" % ctx.home]
    return lib.Result("discover_project.list", None, data, lines)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def add_enter_arguments(parser):
    """Shared flags for ``discover_project.py enter`` / ``swarm.py enter``."""
    parser.add_argument("--goal-text", dest="goal_text")
    parser.add_argument("--goal-file", dest="goal_file")
    parser.add_argument("--goal-stdin", dest="goal_stdin", action="store_true")
    parser.add_argument("--name")
    parser.add_argument("--capabilities")
    parser.add_argument("--max-concurrency", dest="max_concurrency", type=int,
                        default=None)
    parser.add_argument("--wait-plan", dest="wait_plan", type=float, default=0.0)
    parser.add_argument("--claim", action="store_true")
    parser.add_argument("--lease", type=int)
    # A16.2/A16.3
    parser.add_argument("--follow", type=float, default=0.0,
                        help="seconds to follow the board for new work")
    parser.add_argument("--poll-interval", dest="poll_interval", type=float,
                        default=None, help="seconds between follow polls")
    parser.add_argument("--pick", choices=list(PICK_STRATEGIES),
                        default="score", help="candidate pick strategy")
    parser.add_argument("--top-k", dest="top_k", type=int,
                        default=ENTER_CANDIDATE_LIMIT)
    parser.add_argument("--jitter-ms", dest="jitter_ms", type=int, default=0)
    parser.add_argument("--seed", type=int)
    # A18.1 roles / assigned task
    parser.add_argument("--role", choices=["coordinator", "worker"],
                        default=None)
    parser.add_argument("--parent-agent", dest="parent_agent")
    parser.add_argument("--task")
    parser.add_argument("--no-election", dest="no_election", action="store_true",
                        help="freeze this project as election.mode=off at creation")


def add_subcommands(subparsers, top):
    enter = lib.add_subcommand(subparsers, "enter",
                               "deterministic one-command project entry (A15)")
    add_enter_arguments(enter)
    enter.set_defaults(handler=cmd_enter)

    search = lib.add_subcommand(subparsers, "search",
                                "rank existing projects by goal match")
    search.add_argument("--goal-text", dest="goal_text")
    search.add_argument("--goal-file", dest="goal_file")
    search.add_argument("--limit", type=int, default=10)
    search.set_defaults(handler=cmd_search)

    create = lib.add_subcommand(subparsers, "create", "create (or reuse) a project")
    create.add_argument("--name", required=True)
    create.add_argument("--goal-file", dest="goal_file")
    create.add_argument("--goal-statement", dest="goal_statement")
    create.add_argument("--goal-text", dest="goal_text")
    create.add_argument("--goal-stdin", dest="goal_stdin", action="store_true")
    create.add_argument("--slug")
    create.add_argument("--deliverables")
    create.add_argument("--acceptance")
    create.add_argument("--force-new", dest="force_new", action="store_true")
    create.add_argument("--phase", default="discovery")
    create.set_defaults(handler=cmd_create)

    join = lib.add_subcommand(subparsers, "join", "register this agent in a project")
    join.add_argument("--capabilities")
    join.add_argument("--name")
    join.add_argument("--role", choices=["coordinator", "worker"], default=None)
    join.add_argument("--parent-agent", dest="parent_agent")
    join.set_defaults(handler=cmd_join)

    link = lib.add_subcommand(subparsers, "link", "link two projects")
    link.add_argument("--to", required=True)
    link.add_argument("--relation", required=True)
    link.add_argument("--reason", required=True)
    link.set_defaults(handler=cmd_link)

    update = lib.add_subcommand(subparsers, "update",
                                "CAS update of project status/phase/plan/goal")
    update.add_argument("--status")
    update.add_argument("--phase")
    update.add_argument("--plan-version", dest="plan_version", type=int)
    update.add_argument("--goal-file", dest="goal_file")
    update.add_argument("--deadline", metavar="ISO", default=None,
                        help="A19: set PROJECT.json policy.deadline_at "
                             "(YYYY-MM-DDTHH:MM:SSZ, UTC)")
    update.add_argument("--expect-version", dest="expect_version", type=int)
    update.add_argument("--reason")
    update.add_argument("--force", action="store_true",
                        help="v1.2: bypass the completion gate when "
                             "--status completed (recorded as forced)")
    update.set_defaults(handler=cmd_update)

    show = lib.add_subcommand(subparsers, "show", "show a project and its counts")
    show.set_defaults(handler=cmd_show)

    list_cmd = lib.add_subcommand(subparsers, "list", "list all projects")
    list_cmd.set_defaults(handler=cmd_list)


def _handler(args, ctx):
    handler = getattr(args, "handler", None)
    if handler is None:
        raise lib.SwarmError(
            "USAGE",
            "a subcommand is required: "
            "enter|search|create|join|link|update|show|list",
            lib.EXIT_USAGE)
    return handler(args, ctx)


def main(argv=None):
    return lib.run("discover_project", __doc__, add_subcommands, _handler, argv)


if __name__ == "__main__":
    sys.exit(main())
