"""agent-swarm shared library (Python standard library only, 3.9+).

Import has no side effects. Add ``<skill>/scripts`` to ``sys.path`` and
``import swarmlib``; every CLI in this directory does the same.

Every piece of state lives under the resolved *swarm home*; nothing is kept in
process-global variables. JSON is always UTF-8, 2-space indented, trailing
newline. Errors surface as :class:`SwarmError` and map to the exit codes from
CONTRACT section 7.1.

Public API (stable; used by scripts/ and by tests/)
==================================================
Home and configuration
    ``resolve_home(home=None) -> Path``
        Resolution order (CONTRACT A14): explicit flag, ``AGENT_SWARM_HOME``,
        ``~/.agent-swarm.json`` ``{"home": ...}``, ``<cwd>/.agent-swarm`` only
        when it already exists, else ``~/.agent-swarm``. Never resolves inside
        the skill directory. Returns an absolute :class:`pathlib.Path`.
    ``resolve_home_detail(home=None) -> (Path, source, hint)``
        Same resolution with ``source`` in ``flag|env|config|cwd|default`` and
        a hint when an in-skill candidate was rejected.
    ``resolve_home_with_source(home=None) -> (Path, source)``
    ``ensure_home(home) -> Path``
        Create ``home``, ``home/.lock`` and ``home/projects`` (idempotent).
    ``require_home(home) -> Path``
        Raise ``HOME_UNAVAILABLE`` (exit 4) when the home does not exist.
    ``load_config(home) -> dict``
        Deep-merge ``swarm.config.json`` over :data:`DEFAULT_CONFIG`, then
        validate against ``config.schema.json``; raise ``SCHEMA_INVALID``
        (exit 2) on a bad file.
    ``DEFAULT_CONFIG``
        The full defaults document from CONTRACT section 4.1.
    ``config_get(config, "a.b.c", default=None)``
        Dotted lookup helper.

Paths (all return ``pathlib.Path``)
    ``project_dir(home, project_id)``, ``project_json_path(pdir)``,
    ``board_dir(pdir)``, ``task_path(pdir, task_id)``,
    ``claim_path(pdir, task_id)``, ``claim_history_path(pdir, task_id, seq)``,
    ``events_day_path(pdir, ts=None)``, ``pheromone_dir(pdir)``,
    ``pheromone_path(pdir, signal_id)``, ``agent_path(pdir, agent_id)``,
    ``decision_path(pdir, decision_id)``, ``delivery_path(pdir, delivery_id)``,
    ``handoff_path(pdir, task_id, seq)``, ``artifacts_dir(pdir)``,
    ``approvals_dir(pdir)``, ``approval_path(pdir, task_id)``,
    ``ensure_project_dirs(pdir) -> list[Path]``.

Time
    ``now_utc() -> datetime`` (aware UTC, microsecond 0)
    ``ts_str(dt=None) -> "YYYY-MM-DDTHH:MM:SSZ"``
    ``parse_ts(s) -> datetime`` (strict; raises ``ValueError``)
    ``ts_add(ts, seconds) -> ts string``
    ``ts_epoch(ts) -> float``, ``day_of(ts) -> "YYYY-MM-DD"``,
    ``basic_ts(ts) -> "YYYYMMDDTHHMMSSZ"``.

Deadline (A19: three-tier degradation, mapped from Agensh §9.4/§9.5/§9.6)
    ``deadline_state(project, now=None) -> dict``
        Pure read of ``PROJECT.json.policy.deadline_at``. Returns
        ``{defined, phase(normal|delivery|final|expired), remaining_seconds,
        total_seconds, notice, deadline_at}``; raises ``DEADLINE_INVALID``
        (exit 2) when the stored value is not ``YYYY-MM-DDTHH:MM:SSZ``.
    ``validate_deadline(value) -> value`` (``DEADLINE_INVALID`` exit 2),
    ``deadline_nudge(project, now=None) -> {kind, text}`` (Chinese idle /
    delivery / final nudge from Agensh prompts),
    ``require_deadline_allows_claim(project, now=None)`` and
    ``require_deadline_allows_create(project, allow_delivery=False, now=None)``
    map the phase to ``BUDGET_EXHAUSTED`` / ``PHASE_RESTRICTED`` (exit 5).
    Constants: ``DEADLINE_DELIVERY_SECONDS=2700``,
    ``DEADLINE_FINAL_SECONDS=300`` (short budgets get a 300s delivery tier).

JSON and atomic writes
    ``read_json(path) -> object`` (``NOT_FOUND`` exit 4 / ``SCHEMA_INVALID``)
    ``write_json(path, doc)`` (temp file + ``os.replace`` + fsync)
    ``write_json_versioned(path, doc, expected_version) -> doc``
        CAS write: current ``version`` must equal ``expected_version`` else
        ``VERSION_CONFLICT`` (exit 3); writes ``version = expected + 1`` and
        refreshes ``updated_at`` only when the document has that key.
    ``create_json_exclusive(path, doc) -> doc``
        ``os.open(O_CREAT|O_EXCL|O_WRONLY)`` + fsync; raises
        ``FileExistsError`` when the path is taken.

Locking
    ``lock(base_dir, name, timeout=None, stale_seconds=None)`` context manager
        Directory mutex: atomic ``os.mkdir(<base>/.lock/<name>.lock)``, writes
        ``owner.json`` with ``host``/``pid``/``nonce``, exponential backoff with
        jitter, liveness-aware stale recovery by rename (a same-host live pid is
        never reclaimed; release/reclaim verify the nonce), ``LOCK_TIMEOUT``
        (exit 3) on timeout. Missing lock dir on release is not an error. Locks
        are always released via ``finally``.

Identifiers
    ``slugify(name)``, ``new_project_id(name)``, ``next_numeric_id(names, prefix)``,
    ``allocate_numbered(pdir, kind, build_doc) -> doc`` (caller holds the
    project lock; kinds: ``task|delivery|decision|pheromone|handoff``),
    ``next_claim_seq(pdir, task_id) -> int`` (caller holds the project lock;
        a corrupt live claim raises ``SCHEMA_INVALID`` instead of silently
        reusing a fencing seq),
    ``maximum_numeric_id(pdir, kind) -> int``,
    ``new_fencing_token(claim_seq) -> "<seq>-<8hex>"``,
    ``handoff_seq_for_task(pdir, task_id) -> int``,
    ``maximum_handoff_id(pdir) -> int``,
    ``allocate_handoff(pdir, task_id, build_doc) -> (doc, seq, path)``,
    ``normalize_client(client) -> str`` (unknown names map to ``other``).
    Deterministic goal identity (CONTRACT A15.1):
    ``normalize_goal(text)`` (NFKC/strip/lower/whitespace/trailing punctuation),
    ``goal_key(text)`` (sha256(normalize_goal)[:16]),
    ``derive_goal_name(text)`` (first non-empty line, <=80 chars),
    ``deterministic_project_id(text)`` (``P-goal-<12hex>``).
    Regex constants: ``PROJECT_ID_RE`` (6-16 hex suffix; legacy ids stay
    valid), ``GOAL_KEY_RE``, ``TASK_ID_RE``, ``DELIVERY_ID_RE``,
    ``DECISION_ID_RE``, ``HANDOFF_ID_RE``, ``SIGNAL_ID_RE``, ``EVENT_ID_RE``,
    ``AGENT_ID_RE``, ``FENCING_TOKEN_RE``, ``TS_RE``.

Schemas
    ``load_schema(name) -> dict``
        ``schemas/<name>.schema.json`` relative to the skill root; missing
        schema raises ``INTERNAL`` (exit 6) with a clear message.
    ``validate_doc(name, doc) -> list[str]``
        JSON-Schema subset from CONTRACT section 9; ``[]`` means valid, each
        entry is ``"<json path>: <message>"``.
    ``validate_instance(schema, doc) -> list[str]`` lower-level entry point.
    ``validate_pointer(name, "/definitions/goal", doc) -> list[str]``
        Validate a sub-schema while resolving ``$ref`` against the full root
        schema.

Hashing / text
    ``sha256_file(path)``, ``sha256_bytes(b)``, ``sha256_text(s)``,
    ``normalize_text(s)``, ``tokens(s)``, ``text_similarity(a, b)``,
    ``jaccard(a, b)``, ``keyword_overlap(a, b)``,
    ``goal_match_score(goal_text, deliverables, project_doc) -> dict``,
    ``task_similarity(a, b) -> float``, ``dedup_relation(candidate, new) -> str``.

Pheromone and scoring
    ``decay_strength(p0, lam, created_at, now=None) -> float``
        ``clamp(p0 * exp(-lam * age_days), 0, 1)``.
    ``signal_strength(signal, now=None) -> float``
    ``compute_components(task, agent_doc, now=None) -> dict``
    ``normalize_score(base, weights) -> float`` (``base / sum(weights)``)
    ``pheromone_boost(task, signals, config, now=None) -> (float, list)``
    ``score_task(task, agent_doc, project, config, signals=None, now=None) -> dict``
    ``exploration_ratio(project, config, override=None) -> float``
    ``is_exploration_candidate(task, components) -> bool``.

Events
    ``emit_event(pdir, project_id, agent_id, client, session_id, event_type,
    summary, task_id=None, details=None, evidence=None, config=None) -> dict|None``
        Validates and appends under the ``events`` lock (fsync). Applies
        heartbeat dedupe (<60s) and the per-agent rate limit
        (``BUDGET_EXCEEDED`` exit 5; exempt types always recorded).
        Returns ``None`` when a duplicate heartbeat was suppressed.
    ``append_event(pdir, event, config=None) -> dict|None``
        Heartbeat dedupe and the rate window read a process-local, mtime+size
        validated incremental index of the append-only files, so an append does
        not re-parse the whole history under the lock; a foreign append,
        rewrite or truncation triggers a full rebuild.
    ``iter_events(pdir, since_date=None) -> iterator`` (oldest first),
    ``read_event_files(pdir) -> [(path, lineno, text)]``,
    ``last_event_for_agent(pdir, agent_id) -> dict|None``,
    ``count_agent_events_since(pdir, agent_id, seconds) -> int``.

Agents and project helpers
    ``load_project(home, project_id, validate=False) -> dict``
    ``read_task(pdir, task_id) -> dict``, ``all_tasks(pdir) -> list``
    ``all_deliveries``, ``all_agents``, ``all_decisions``, ``all_handoffs``,
    ``all_pheromone_signals``, ``live_claims``, ``project_summary(pdir)``,
    ``read_agent(pdir, agent_id) -> dict|None``,
    ``first_entrant(project) -> str|None``, ``is_first_entrant(project, agent_id)``,
    ``active_peers(pdir, agent_id, config, now=None) -> list`` (v1.3 先入后出),
    ``ensure_agent(pdir, project_id, agent_id, client, capabilities=None,
    name=None, session_id="", max_concurrency=None) -> (dict, bool)``,
    ``update_agent(pdir, agent_id, patch_fn) -> dict``,
    ``update_agent_tasks(pdir, agent_id, add=None, remove=None) -> dict|None``,
    ``task_deps_satisfied(pdir, task, tasks_by_id=None) -> (bool, list)``,
    ``find_dependency_cycles(deps_by_id) -> list``,
    ``claim_ref(claim) -> dict``, ``archive_claim(pdir, claim, status) -> dict``,
    ``claim_is_expired(claim, now=None) -> bool``,
    ``resolve_artifact_path(pdir, rel_path) -> Path`` (rejects escapes).

Human approval gate (v1.4; written by ``scripts/approval.py``)
    ``approvals_dir(pdir)``, ``approval_path(pdir, task_id)``,
    ``all_approvals(pdir)``, ``read_approval(pdir, task_id)``,
    ``approval_is_expired(doc, now=None)``, ``is_approval_active(doc, now=None)``,
    ``active_approval(pdir, now=None)`` (the project's single pending question),
    ``approval_for_task(pdir, task_id)``, ``expire_approvals(pdir, now=None)``
    (lazy ``asked`` -> ``expired``; caller holds the project lock),
    ``pending_approval_tasks(pdir, now=None)``, ``approval_state(pdir, now=None)``
    (``{"active", "pending"}``). Constants: ``APPROVAL_STATUSES``,
    ``APPROVAL_DECISIONS``, ``APPROVAL_TERMINAL_STATUSES``,
    ``APPROVAL_DEFAULT_TTL_SECONDS=1800``, ``APPROVAL_ID_RE``.

Errors and CLI
    ``SwarmError(code, message, exit_code=2, details=None)``
    ``add_common_args(parser, suppressed=False)``, ``make_parser(prog, desc)``,
    ``Ctx(args, script)``, ``Result(command, project_id, data, lines)``,
    ``run(script, description, add_subcommands, handler, argv=None)``
        Parses, invokes ``handler(args, ctx) -> Result``, prints exactly one
        JSON envelope (CONTRACT 7.1) or human lines, and returns the exit code.
    Exit-code constants: ``EXIT_OK=0``, ``EXIT_USAGE=2``, ``EXIT_CONFLICT=3``,
    ``EXIT_NOT_FOUND=4``, ``EXIT_POLICY=5``, ``EXIT_INTERNAL=6``.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import datetime
import difflib
import hashlib
import json
import math
import os
import pathlib
import random
import re
import secrets
import shutil
import socket
import sys
import threading
import time
import traceback
import unicodedata

# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #

SKILL_VERSION = "1.15.2"
SKILL_ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS_DIR = SKILL_ROOT / "scripts"
SCHEMAS_DIR = SKILL_ROOT / "schemas"
TEMPLATES_DIR = SKILL_ROOT / "templates"

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_CONFLICT = 3
EXIT_NOT_FOUND = 4
EXIT_POLICY = 5
EXIT_INTERNAL = 6

TS_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

PROJECT_ID_RE = re.compile(r"^P-[a-z0-9][a-z0-9-]{0,39}-[0-9a-f]{6,16}$")
GOAL_KEY_RE = re.compile(r"^[0-9a-f]{16}$")
TRAILING_GOAL_PUNCT = "。．.,;；:：!?！？、)]}】》\"'`"
TASK_ID_RE = re.compile(r"^T-[0-9]{3,}$")
DELIVERY_ID_RE = re.compile(r"^DL-[0-9]{3,}$")
DECISION_ID_RE = re.compile(r"^D-[0-9]{3,}$")
HANDOFF_ID_RE = re.compile(r"^H-[0-9]{3,}$")
APPROVAL_ID_RE = re.compile(r"^AP-T-[0-9]{3,}$")
SIGNAL_ID_RE = re.compile(r"^PH-[0-9]{3,}$")
EVENT_ID_RE = re.compile(r"^E-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{4}$")
AGENT_ID_RE = re.compile(r"^A-[a-z0-9][a-z0-9-]{1,59}$")
FENCING_TOKEN_RE = re.compile(r"^[0-9]+-[0-9a-f]{8}$")
DEP_ID_RE = re.compile(r"^T-[0-9]{3,}$")

PROJECT_STATUSES = ["active", "paused", "completed", "archived"]
PROJECT_PHASES = ["discovery", "design", "implementation", "integration"]
TASK_STATUSES = [
    "proposed", "ready", "claimed", "in_progress", "review", "completed",
    "blocked", "failed", "cancelled", "superseded", "needs_approval",
    "dropped",
]
TASK_TYPES = [
    "research", "design", "implementation", "testing", "integration",
    "verification", "documentation", "operations",
]
RISK_LEVELS = ["low", "medium", "high"]
CLAIM_STATUSES = ["active", "released", "expired", "taken_over", "completed"]
CLIENTS = [
    "dsh", "zcode", "workbuddy", "qwen", "claude-code", "codex", "doubao",
    "claude_code", "pi", "opencode", "agy", "qoder", "zhipu_autoclaw", "qianwen_office", "other",
]
APPROVAL_STATUSES = ["asked", "approved", "rejected", "cancelled", "expired"]
APPROVAL_DECISIONS = ["approve", "reject"]
APPROVAL_TERMINAL_STATUSES = {"approved", "rejected", "cancelled", "expired"}
APPROVAL_DEFAULT_TTL_SECONDS = 1800
# v1.10 approval question discipline (borrowed from dsh-superagent's
# "one concrete question at a time" + reply word ceiling): a question shown to
# the user must be *one* answerable question and stay within APPROVAL_MAX_WORDS
# words, so it reaches the person instead of drowning inside a report. CJK
# characters count one word each; ASCII/Latin word tokens count one per token
# (mirrors dsh-superagent's segmentation rule for mixed text).
APPROVAL_MAX_WORDS = 100
APPROVAL_QUESTION_MARKS = ("?", "？")
APPROVAL_QUESTION_HINTS = ("是否", "吗？", "能否", "能不能", "可否", "要不要", "请确认", "approve?", "yes/no")
CAPABILITIES = [
    "research", "design", "implementation", "testing", "integration",
    "verification", "documentation", "operations",
]
EVENT_TYPES = [
    "project.created", "project.linked", "project.updated", "project.phase_changed",
    "project.completed",
    "agent.joined", "agent.heartbeat", "agent.left",
    "task.created", "task.updated", "task.claimed", "task.renewed", "task.released",
    "task.taken_over", "task.progress", "task.blocked", "task.unblocked",
    "task.completed", "task.failed", "task.cancelled", "task.superseded",
    "task.approved", "task.rejected", "task.dropped",
    "research.published", "decision.recorded", "handoff.created",
    "delivery.submitted", "delivery.verified", "delivery.rejected",
    "pheromone.adjusted", "budget.warning", "budget.exceeded", "error.reported",
    "election.opened", "election.platform_submitted", "election.vote_opened",
    "election.vote_cast", "election.sealed", "election.acclaimed",
    "election.fallback", "election.reelected", "election.waiting",
    "election.skipped", "election.quorum_failed", "election.vote_waiting", "planner.transferred",
    "closure.transferred", "plan.integrated", "attention.fallback",
    "attention.transferred",
    # v1.14 handover / checkpoint
    "task.checkpoint", "task.yielded", "task.resumed", "task.at_risk",
    "agent.fatigued",
]
PHEROMONE_KINDS = [
    "success_path", "failure_path", "knowledge_reuse", "collaboration_need",
    "congestion", "verified_constraint",
]
EVENT_RATE_EXEMPT = {
    "task.completed", "task.failed", "delivery.verified", "error.reported",
    "task.checkpoint", "task.yielded", "task.resumed", "task.at_risk",
    "agent.fatigued",
    "election.opened", "election.platform_submitted", "election.vote_opened",
    "election.vote_cast", "election.sealed", "election.acclaimed",
    "election.fallback", "election.reelected", "election.waiting",
    "election.skipped", "election.quorum_failed", "election.vote_waiting", "planner.transferred",
    "closure.transferred", "plan.integrated", "attention.fallback",
    "attention.transferred",
}
TERMINAL_TASK_STATUSES = {"completed", "cancelled", "superseded", "dropped"}
# v1.5 task atomicity bounds: a task must be one claimable/verifiable work package.
MAX_TASK_ACCEPTANCE_CRITERIA = 6
MAX_TASK_OUTPUTS = 4
MAX_TASK_ESTIMATED_COST = 8
MAX_TASK_OBJECTIVE_CHARS = 400
TASK_CHAIN_MARKERS = (
    "然后", "并且", "以及", "同时", "接着", "再发布",
    "and then", "；", "; ",
)
CLAIMABLE_TASK_STATUSES = {"ready", "needs_approval"}
CLAIM_BEARING_STATUSES = {"claimed", "in_progress"}
CLAIM_NULL_STATUSES = {
    "proposed", "ready", "blocked", "failed", "needs_approval", "completed",
    "cancelled", "superseded", "dropped", "review",
}
LOCK_TIMEOUT_SECONDS = 30.0
STALE_LOCK_SECONDS = 120.0
# Review SW-1: ``write_json_versioned`` serializes its read-compare-write under a
# lock scoped to the target *file* (``<parent>/.lock/.version-<name>.lock``).
# That lock is a leaf: callers may hold a project/task lock while taking it, but
# nothing ever takes a project/task lock while holding it, so the ordering can
# never deadlock. The critical section is a few milliseconds; the stale budget is
# deliberately much shorter than the project lock's 120s.
VERSION_LOCK_TIMEOUT_SECONDS = 15.0
VERSION_LOCK_STALE_SECONDS = 60.0
# Review SW-5: Windows sharing violations (antivirus, a network share, a slow
# disk) can hold a file for longer than the old ~1.5s retry budget, after which
# the bare ``PermissionError`` surfaced as a generic INTERNAL (exit 6). Retry
# with an exponential backoff for a real budget and, when it is exhausted, raise
# an explicit ``FILE_BUSY`` (exit 3) that names the locked path. The budget is
# overridable through ``AGENT_SWARM_FILE_RETRY_SECONDS`` (tests / slow shares).
FILE_RETRY_SECONDS = 10.0
FILE_RETRY_MIN_DELAY_SECONDS = 0.005
FILE_RETRY_MAX_DELAY_SECONDS = 0.25

DEFAULT_CONFIG = {
    "version": 1,
    "defaults": {
        "lease_seconds": 1800,
        "claim_renew_seconds": 300,
        "enter_poll_interval_seconds": 5,
        "plan_lease_seconds": 900,
        "lock_timeout_seconds": 30,
        "stale_lock_seconds": 120,
        "max_open_tasks": 60,
        "max_task_depth": 4,
        "max_events_per_minute": 40,
        "max_agents_per_client": 4,
        "coordinator_max_concurrency": 3,
        "worker_max_concurrency": 1,
        "agent_stale_seconds": 900,
        "max_tasks_per_agent_session": 12,
        "max_verify_rounds": 3,
        "dedup_similarity_threshold": 0.6,
        "goal_similarity_threshold": 0.92,
        "approval": {
            # 审批人机协同：默认开启自动决策，但只自动批准「安全」的（dry-run /
            # 低风险）；高风险且非 dry-run 的留给人类在面板一键批准/拒绝。
            "auto_decide": True,
            "auto_approve_dry_run": True,      # 摘要含 dry-run/不执行实际删除 → 自动批准
            "auto_approve_risk_levels": ["low"],  # 这些风险级别自动批准（用户可加 high 全自动）
            "deny_when_unsafe": False,          # 高风险非 dry-run 是否自动拒绝（默认留给人类）
        },
        "election": {
            "mode": "auto",
            "campaign_window_seconds": 120,
            "vote_window_seconds": 30,
            "max_rounds": 3,
            "activity_window_seconds": 180,
        },
        "score_weights": {
            "capability": 0.30, "priority": 0.20, "urgency": 0.15,
            "benefit": 0.20, "cost": 0.10, "load": 0.05,
        },
    },
    "pheromone": {
        "max_boost": 0.15,
        "prune_below_strength": 0.05,
        "prune_older_than_days": 30,
        "decay_lambda_by_kind": {
            "success_path": 0.01, "failure_path": 0.02, "knowledge_reuse": 0.005,
            "collaboration_need": 0.05, "congestion": 0.2, "verified_constraint": 0.0002,
        },
    },
    "exploration": {
        "phase_ratios": {
            "discovery": 0.7, "design": 0.5, "implementation": 0.25,
            "integration": 0.15,
        },
        "pool_size": 5,
    },
    "budget": {"max_total_tasks": 500},
}

PROJECT_DIRS = [
    "board/tasks", "board/claims/history", "board/events", "board/pheromone",
    "board/pheromone/archive", "board/checkpoints", "agents", "research",
    "decisions", "handoffs", "handovers", "artifacts", "tests", "delivery",
    ".lock",
]

STOPWORDS = {
    "that", "this", "with", "from", "have", "will", "your", "yours", "their",
    "there", "these", "those", "which", "while", "when", "where", "what",
    "into", "over", "under", "about", "after", "before", "between", "through",
    "should", "could", "would", "must", "need", "needs", "make", "made",
    "then", "than", "them", "they", "also", "each", "every", "some", "such",
    "only", "other", "same", "more", "most", "very", "just", "like", "well",
    "task", "tasks", "work", "done", "use", "used", "using", "agent", "agents",
    "swarm", "project",
}

MUTABLE_TASK_FIELDS = [
    "title", "objective", "inputs", "outputs", "dependencies",
    "acceptance_criteria", "required_capabilities", "priority",
    "estimated_cost", "risk_level", "type", "parent_task_id", "deadline",
    "benefit", "tags", "notes",
]

_PREFIX_KIND = {
    "task": ("T", 3),
    "delivery": ("DL", 3),
    "decision": ("D", 3),
    "pheromone": ("PH", 3),
    "handoff": ("H", 3),
}

# --------------------------------------------------------------------------- #
# Deadline / three-tier degradation (A19)
# --------------------------------------------------------------------------- #
# Agensh ends a run in three steps (new work -> integration -> finalize):
#
#   phase     condition                                  behavior
#   normal    remaining > delivery threshold             full command set
#   delivery  remaining <= delivery threshold            no new feature tasks
#   final     remaining <= finalize reserve (300s)       submit/verify/handoff/
#                                                         release/seal only
#   expired   remaining <= 0                             same as final, notice
#
# The deadline itself is stored in PROJECT.json.policy.deadline_at, not in
# swarm.config.json: policy is a free-form map (schemas/project.schema.json has
# "additionalProperties": true) so old projects stay valid, no schema migration
# is needed, and the value travels with the project instead of with one machine.
# All timestamps are UTC; nothing here performs I/O (deadline_state is pure).
DEADLINE_POLICY_FIELD = "deadline_at"
DEADLINE_DELIVERY_SECONDS = 2700        # long budget: last 45 min = delivery
DEADLINE_FINAL_SECONDS = 300            # last 5 min = finalize only
DEADLINE_SHORT_TOTAL_SECONDS = 2700     # total <= 45 min is a "short budget" ...
DEADLINE_SHORT_DELIVERY_SECONDS = 300   # ... whose delivery tier is the last 5 min
DEADLINE_ALLOWED_FINAL = ["submit", "verify", "handoff", "release", "seal"]

DEADLINE_NOTICE_UNDEFINED = "未设置截止期：不限制新任务"
DEADLINE_NOTICE_NORMAL = "正常阶段：剩余 {remaining} 秒，可继续发新任务"
DEADLINE_NOTICE_DELIVERY_LONG = ("45 分钟档：停止派发新功能，只做集成/合并/验证")
DEADLINE_NOTICE_DELIVERY_SHORT = ("5 分钟档：停止派发新功能，只做集成/合并/验证")
DEADLINE_NOTICE_FINAL = (
    "最后 {remaining} 秒：停止新工作，只做 submit/verify/handoff/release/seal")
DEADLINE_NOTICE_EXPIRED = (
    "预算已耗尽：拒绝新 claim/create，只做 submit/verify/handoff/release/seal")

# Chinese nudge copy, adapted from Agensh prompts/idle.txt,
# idle_delivery.txt, deadline_5m.txt (research notes §9.5).
DEADLINE_NUDGE_IDLE = (
    "现在没有可领任务（或都被认领/依赖未完成）。先不要退出蜂群：\n"
    "1) publish_event.py inbox --limit 32 看有没有未处理的交付/接管/交接；\n"
    "2) validate_task.py list --status review 看有没有可验收的交付；\n"
    "3) 对你最近完成的产物做一次复验（重跑测试、核对 sha256、补 tests/ 证据）；\n"
    "4) 若发现缺口，按去重规则建 1 个更小的任务（--dedup-mode strict）。\n"
    "做完这些再 enter --follow --claim。不要空转、不要等人类。")
DEADLINE_NUDGE_DELIVERY = (
    "进入交付阶段。停止派发新功能。只做四件事：\n"
    "1) 验证关键产物能端到端跑通（完整构建 + 冒烟测试，命令与输出写 tests/）；\n"
    "2) 把已完成但未提交的交付全部 submit，未合并/未集成的工作先合并到主交付；\n"
    "3) 修集成问题：依赖冲突、路径、契约不一致；\n"
    "4) 把阻塞写进 publish_event.py emit --type task.blocked（谁需要什么）。\n"
    "不新开 discovery/design 任务。未合并/未提交的工作不算完成。")
DEADLINE_NUDGE_FINAL = (
    "最后 {remaining_seconds} 秒。立即停止新工作。只允许："
    "validate_delivery.py submit、validate_delivery.py verify、"
    "publish_event.py handoff、claim_task.py release、swarm.py seal。"
    "每个在跑的 worker 报告：手上任务 ID、产物路径、测试结果、未完成原因。"
    "协调者执行 swarm.py seal 并把 PROJECT.json.status 置为 completed"
    "（只有 seal 通过才允许）。")


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #

class SwarmError(Exception):
    """A deterministic, contract-mapped failure.

    ``code`` is the machine error code (SCHEMA_INVALID, CLAIM_TAKEN, ...),
    ``exit_code`` is one of EXIT_USAGE/EXIT_CONFLICT/EXIT_NOT_FOUND/
    EXIT_POLICY/EXIT_INTERNAL, ``details`` is a JSON-serialisable dict.
    """

    def __init__(self, code, message, exit_code=EXIT_USAGE, details=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = int(exit_code)
        self.details = details or {}

    def to_dict(self):
        return {"code": self.code, "message": self.message, "details": self.details}


# --------------------------------------------------------------------------- #
# Time helpers
# --------------------------------------------------------------------------- #

def now_utc():
    """Current UTC time with microseconds removed (contract precision)."""
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)


def ts_str(dt=None):
    """Format an aware datetime (default: now) as ``YYYY-MM-DDTHH:MM:SSZ``."""
    if dt is None:
        dt = now_utc()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(datetime.timezone.utc).strftime(TS_FORMAT)


def parse_ts(value):
    """Strictly parse a contract timestamp; raise ``ValueError`` otherwise."""
    if not isinstance(value, str) or not TS_RE.match(value):
        raise ValueError("timestamp must match YYYY-MM-DDTHH:MM:SSZ: %r" % (value,))
    return datetime.datetime.strptime(value, TS_FORMAT).replace(
        tzinfo=datetime.timezone.utc)


def ts_add(ts, seconds):
    """Return ``ts`` moved forward by integer ``seconds`` (may be negative)."""
    return ts_str(parse_ts(ts) + datetime.timedelta(seconds=int(seconds)))


def ts_epoch(ts):
    """Unix timestamp for a contract timestamp."""
    return parse_ts(ts).timestamp()


def day_of(ts):
    """UTC date shard (``YYYY-MM-DD``) for a timestamp."""
    return parse_ts(ts).strftime("%Y-%m-%d")


def basic_ts(ts=None):
    """Compact UTC timestamp used inside event ids."""
    if ts is None:
        return now_utc().strftime("%Y%m%dT%H%M%SZ")
    return parse_ts(ts).strftime("%Y%m%dT%H%M%SZ")


def hours_since(ts, now=None):
    now = now or now_utc()
    return (now - parse_ts(ts)).total_seconds() / 3600.0


def age_days(ts, now=None):
    now = now or now_utc()
    return max(0.0, (now - parse_ts(ts)).total_seconds()) / 86400.0


# --------------------------------------------------------------------------- #
# Deadline / three-tier degradation (A19). Pure functions; no I/O.
# --------------------------------------------------------------------------- #

def _deadline_error(raw):
    return SwarmError(
        "DEADLINE_INVALID",
        "PROJECT.json policy.%s must be an ISO-8601 UTC timestamp "
        "YYYY-MM-DDTHH:MM:SSZ (got %r)" % (DEADLINE_POLICY_FIELD, raw),
        EXIT_USAGE,
        {"deadline_at": raw, "expected": "YYYY-MM-DDTHH:MM:SSZ",
         "example": ts_str(now_utc() + datetime.timedelta(hours=6))})


def validate_deadline(value):
    """Validate a deadline string; return it unchanged or raise exit 2."""
    if not isinstance(value, str) or not TS_RE.match(value):
        raise _deadline_error(value)
    try:
        parse_ts(value)
    except ValueError:
        raise _deadline_error(value)
    return value


def _deadline_datetime(project):
    """Return ``(raw, datetime|None)`` for the project deadline."""
    policy = (project or {}).get("policy") or {}
    raw = policy.get(DEADLINE_POLICY_FIELD)
    if not raw:
        return None, None
    try:
        return raw, parse_ts(raw)
    except (TypeError, ValueError):
        raise _deadline_error(raw)


def deadline_total_seconds(project, deadline_dt=None):
    """Total budget in seconds (``deadline_at - PROJECT.created_at``) or None.

    ``total_seconds`` decides whether the run is a short budget: when it cannot
    be derived (missing/invalid created_at) the long tier is used conservatively.
    """
    if deadline_dt is None:
        _raw, deadline_dt = _deadline_datetime(project)
    if deadline_dt is None:
        return None
    created = (project or {}).get("created_at")
    if not created:
        return None
    try:
        created_dt = parse_ts(created)
    except (TypeError, ValueError):
        return None
    return int(round((deadline_dt - created_dt).total_seconds()))


def _deadline_notice(phase, remaining, delivery_threshold):
    if phase == "expired":
        return DEADLINE_NOTICE_EXPIRED
    if phase == "final":
        return DEADLINE_NOTICE_FINAL.replace("{remaining}", str(remaining))
    if phase == "delivery":
        template = (DEADLINE_NOTICE_DELIVERY_SHORT
                    if delivery_threshold <= DEADLINE_SHORT_DELIVERY_SECONDS
                    else DEADLINE_NOTICE_DELIVERY_LONG)
        return template
    return DEADLINE_NOTICE_NORMAL.replace("{remaining}", str(remaining))


def deadline_state(project, now=None):
    """Pure three-tier deadline state for a PROJECT.json document.

    ``remaining = deadline_at - now`` and the phase is chosen in this order:
    expired (remaining <= 0), final (remaining <= 300s), delivery (remaining <=
    delivery threshold), normal. The delivery threshold is 2700s for a long
    budget and 300s when the total budget (deadline_at - created_at) is at most
    2700s, mirroring Agensh's "long run 45min / short run 5min" split.
    An absent deadline means ``defined=False`` and every command behaves
    exactly as before this feature.
    """
    raw, deadline_dt = _deadline_datetime(project)
    now_dt = now or now_utc()
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=datetime.timezone.utc)
    if raw is None:
        return {
            "defined": False,
            "phase": "normal",
            "remaining_seconds": 0,
            "total_seconds": None,
            "notice": DEADLINE_NOTICE_UNDEFINED,
            "deadline_at": None,
        }
    remaining = int(round((deadline_dt - now_dt).total_seconds()))
    total = deadline_total_seconds(project, deadline_dt)
    delivery_threshold = DEADLINE_DELIVERY_SECONDS
    if total is not None and total <= DEADLINE_SHORT_TOTAL_SECONDS:
        delivery_threshold = DEADLINE_SHORT_DELIVERY_SECONDS
    if remaining <= 0:
        phase = "expired"
    elif remaining <= DEADLINE_FINAL_SECONDS:
        phase = "final"
    elif remaining <= delivery_threshold:
        phase = "delivery"
    else:
        phase = "normal"
    return {
        "defined": True,
        "phase": phase,
        "remaining_seconds": remaining,
        "total_seconds": total,
        "notice": _deadline_notice(phase, remaining, delivery_threshold),
        "deadline_at": raw,
    }


def deadline_nudge(project, now=None):
    """Chinese idle / delivery / final nudge for a timed-out ``enter``.

    Returns ``{"kind": "idle"|"delivery"|"final", "text": ...}``; the caller
    adds ``since_seconds`` (seconds since the last board event). ``expired``
    uses the final text with ``remaining_seconds`` clamped to 0.
    """
    state = deadline_state(project, now)
    if state["phase"] == "delivery":
        kind, text = "delivery", DEADLINE_NUDGE_DELIVERY
    elif state["phase"] in ("final", "expired"):
        kind = "final"
        text = DEADLINE_NUDGE_FINAL.replace(
            "{remaining_seconds}", str(max(0, state["remaining_seconds"])))
    else:
        kind, text = "idle", DEADLINE_NUDGE_IDLE
    return {"kind": kind, "text": text}


def _deadline_exhausted(state):
    return SwarmError(
        "BUDGET_EXHAUSTED",
        "deadline %s is in the %s phase (remaining %ss); new claims and new "
        "tasks are refused - allowed: %s"
        % (state["deadline_at"], state["phase"], state["remaining_seconds"],
           ", ".join(DEADLINE_ALLOWED_FINAL)),
        EXIT_POLICY,
        {"phase": state["phase"],
         "remaining_seconds": state["remaining_seconds"],
         "deadline_at": state["deadline_at"],
         "allowed": list(DEADLINE_ALLOWED_FINAL)})


def require_deadline_allows_claim(project, now=None):
    """Refuse a new claim/takeover in the final/expired tier (exit 5)."""
    state = deadline_state(project, now)
    if state["phase"] in ("final", "expired"):
        raise _deadline_exhausted(state)
    return state


def require_deadline_allows_create(project, allow_delivery=False, now=None):
    """Refuse a new task in final/expired (exit 5) or delivery (exit 5).

    ``allow_delivery=True`` (``validate_task.py create --allow-delivery-task``)
    permits task creation during the delivery tier; final/expired can never be
    bypassed because that tier exists only to save state, not to start work.
    """
    state = deadline_state(project, now)
    if state["phase"] in ("final", "expired"):
        raise _deadline_exhausted(state)
    if state["phase"] == "delivery" and not allow_delivery:
        raise SwarmError(
            "PHASE_RESTRICTED",
            "deadline %s is in the delivery phase (remaining %ss): new tasks "
            "are refused by default - pass --allow-delivery-task to create one "
            "anyway, or only do integration/verification work"
            % (state["deadline_at"], state["remaining_seconds"]),
            EXIT_POLICY,
            {"phase": "delivery",
             "remaining_seconds": state["remaining_seconds"],
             "deadline_at": state["deadline_at"],
             "allow_delivery_task": False,
             "hint": "re-run with --allow-delivery-task"})
    return state


# --------------------------------------------------------------------------- #
# JSON helpers and atomic writes
# --------------------------------------------------------------------------- #

def json_text(doc):
    return json.dumps(doc, ensure_ascii=False, indent=2) + "\n"


def json_compact(doc):
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":"))


def _file_retry_seconds():
    """Effective retry budget; ``AGENT_SWARM_FILE_RETRY_SECONDS`` overrides it."""
    raw = os.environ.get("AGENT_SWARM_FILE_RETRY_SECONDS")
    if raw is None:
        return FILE_RETRY_SECONDS
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        return FILE_RETRY_SECONDS


def _is_transient_file_error(exc):
    """True for Windows sharing/lock violations (ERROR_SHARING_VIOLATION etc.)."""
    return (isinstance(exc, PermissionError)
            or getattr(exc, "winerror", None) in (5, 32))


def _file_retry_delay(attempt):
    capped = min(attempt, 6)
    return (min(FILE_RETRY_MAX_DELAY_SECONDS,
                FILE_RETRY_MIN_DELAY_SECONDS * (2 ** capped))
            + random.uniform(0.0, 0.003))


def _raise_file_busy(path, seconds, last_error):
    """Review SW-5: explicit error instead of a bare PermissionError/INTERNAL."""
    raise SwarmError(
        "FILE_BUSY",
        "file stayed locked by another process for %.1fs: %s: %s"
        % (seconds, path, last_error),
        EXIT_CONFLICT,
        {"path": str(path), "retry_seconds": seconds,
         "winerror": getattr(last_error, "winerror", None)})


def _read_text_with_retry(path, retry_seconds=None):
    """Read UTF-8 text, retrying transient Windows sharing violations.

    Review SW-5: the budget defaults to ``FILE_RETRY_SECONDS`` (10s) and is
    parameterisable per call; exhausting it raises ``FILE_BUSY`` (exit 3)
    instead of leaking a bare ``PermissionError`` that the CLI would report as
    an opaque INTERNAL error.
    """
    budget = (_file_retry_seconds() if retry_seconds is None
              else max(0.0, float(retry_seconds)))
    deadline = time.monotonic() + budget
    attempt = 0
    last_error = None
    while True:
        try:
            return path.read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            raise
        except OSError as exc:
            if not _is_transient_file_error(exc):
                raise
            last_error = exc
            if time.monotonic() >= deadline:
                _raise_file_busy(path, budget, last_error)
            time.sleep(_file_retry_delay(attempt))
            attempt += 1


def read_json(path):
    """Read a UTF-8 JSON document; NOT_FOUND (4) / SCHEMA_INVALID (2).

    A UTF-8 BOM is tolerated on input (Windows editors add one); files written
    by this library never contain a BOM. Transient Windows sharing violations
    from concurrent atomic replaces are retried; when the retry budget is
    exhausted the error is ``FILE_BUSY`` (exit 3, see review SW-5), not a bare
    INTERNAL.
    """
    path = pathlib.Path(path)
    try:
        text = _read_text_with_retry(path)
    except FileNotFoundError:
        raise SwarmError("NOT_FOUND", "file not found: %s" % path,
                         EXIT_NOT_FOUND, {"path": str(path)})
    except SwarmError:
        raise
    except OSError as exc:
        raise SwarmError("INTERNAL", "cannot read %s: %s" % (path, exc),
                         EXIT_INTERNAL, {"path": str(path)})
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise SwarmError("SCHEMA_INVALID",
                         "invalid JSON in %s: %s" % (path, exc),
                         EXIT_USAGE, {"path": str(path)})


def _replace_with_retry(tmp, path, retry_seconds=None):
    """``os.replace`` with the SW-5 retry budget; exhaustion -> FILE_BUSY (3)."""
    budget = (_file_retry_seconds() if retry_seconds is None
              else max(0.0, float(retry_seconds)))
    deadline = time.monotonic() + budget
    attempt = 0
    last_error = None
    while True:
        try:
            os.replace(str(tmp), str(path))
            return
        except OSError as exc:
            if not _is_transient_file_error(exc):
                raise
            last_error = exc
            if time.monotonic() >= deadline:
                _raise_file_busy(path, budget, last_error)
            time.sleep(_file_retry_delay(attempt))
            attempt += 1


def _atomic_write_text(path, text):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / (".%s.tmp.%d.%s" % (path.name, os.getpid(),
                                            secrets.token_hex(4)))
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        _replace_with_retry(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def write_json(path, doc):
    """Atomically write a JSON document (temp file in the same dir + replace)."""
    _atomic_write_text(path, json_text(doc))
    return doc


def _version_lock(path):
    """Per-target-file lock serializing a versioned CAS read-compare-write.

    Review SW-1: without this lock two processes can both read version=N, both
    pass the CAS check and both write N+1 — the later write silently discards the
    earlier one (lost ``current_tasks`` when a heartbeat and a claim interleave).
    The lock lives next to the file (``<parent>/.lock/.version-<name>.lock``) so
    unrelated projects/files never contend, and it is always taken *inside* the
    caller's project/task lock (leaf lock) — see the ordering note on
    ``VERSION_LOCK_TIMEOUT_SECONDS``.
    """
    path = pathlib.Path(path)
    return lock(path.parent, ".version-%s" % path.name,
                timeout=VERSION_LOCK_TIMEOUT_SECONDS,
                stale_seconds=VERSION_LOCK_STALE_SECONDS)


def write_json_versioned(path, doc, expected_version):
    """CAS write, atomic across processes; returns the written document.

    The ``read_json`` -> compare -> ``write_json`` sequence runs under a
    per-target-file lock, so the compare-and-set is genuinely atomic: a
    concurrent writer either observes the new version (``VERSION_CONFLICT``) or
    waits and applies its update to the fresh document. Readers do not need the
    lock because ``write_json`` publishes with an atomic replace.
    """
    path = pathlib.Path(path)
    with _version_lock(path):
        current = read_json(path)
        # Missing version = legacy/fixture document: treat as v0 for CAS so
        # versionless seed tasks (e2e fixtures) can be claimed. The stored
        # version is still checked, so a stale None after a write conflicts.
        actual = current.get("version")
        if actual is None:
            actual = 0
        expected = 0 if expected_version is None else int(expected_version)
        if actual != expected:
            raise SwarmError(
                "VERSION_CONFLICT",
                "version conflict on %s: expected %s, found %s"
                % (path.name, expected_version, actual),
                EXIT_CONFLICT,
                {"path": str(path), "expected": expected_version, "actual": actual})
        new_doc = copy.deepcopy(doc)
        new_doc["version"] = int(expected) + 1
        if "updated_at" in new_doc:
            new_doc["updated_at"] = ts_str()
        write_json(path, new_doc)
        return new_doc


def create_json_exclusive(path, doc):
    """Create a JSON file atomically; raises FileExistsError if the name is taken.

    Crash consistency (audit P1-7): the payload is first written to a sibling
    temp file with fsync, then published with ``os.link()`` — link fails with
    FileExistsError when the destination exists, so exclusivity is preserved and
    a crash can never leave a half-written claim/agent/lease file behind. On
    filesystems without hard links (some FAT/SMB shares) the function falls back
    to the previous O_CREAT|O_EXCL direct write.
    """
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json_text(doc)).encode("utf-8")
    tmp = path.with_name("%s.%d.%s.tmp" % (path.name, os.getpid(),
                                           os.urandom(4).hex()))
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    fd = os.open(str(tmp), flags, 0o644)
    try:
        view = memoryview(data)
        written = 0
        while written < len(view):
            written += os.write(fd, view[written:])
        os.fsync(fd)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            os.unlink(str(tmp))
        except OSError:
            pass
        raise
    else:
        os.close(fd)
    try:
        try:
            os.link(str(tmp), str(path))
        except FileExistsError:
            raise
        except OSError:
            # No hard-link support on this filesystem: exclusive direct write.
            fd = os.open(str(path), flags, 0o644)
            try:
                view = memoryview(data)
                written = 0
                while written < len(view):
                    written += os.write(fd, view[written:])
                os.fsync(fd)
            except Exception:
                try:
                    os.close(fd)
                except OSError:
                    pass
                try:
                    os.unlink(str(path))
                except OSError:
                    pass
                raise
            else:
                os.close(fd)
    finally:
        try:
            os.unlink(str(tmp))
        except OSError:
            pass
    return doc


# --------------------------------------------------------------------------- #
# Directory mutex
# --------------------------------------------------------------------------- #
# Review SW-3: stale recovery used to trust only the directory mtime, so a
# holder stuck in a >STALE_LOCK_SECONDS critical section (slow disk, breakpoint,
# long GC) could have its lock renamed and deleted, producing two holders; the
# release path also removed whatever directory happened to sit at the path,
# which could be a successor's lock. owner.json now carries ``host``/``pid``
# (liveness probe) plus a random ``nonce`` (ownership check): a same-host live
# pid is never reclaimed, and both the reclaim and the release re-read the
# nonce and back off when the directory is no longer ours.

_LOCK_HOST = socket.gethostname().strip().lower()
_LOCK_OWNER_QUERY = 0x1000  # PROCESS_QUERY_LIMITED_INFORMATION


def _win_pid_alive(pid):
    """Windows liveness probe: OpenProcess proves whether the pid exists.

    ``os.kill(pid, 0)`` terminates the process on Windows, so it cannot be used
    here. Access denied (ERROR_ACCESS_DENIED=5) still proves the process exists
    (it belongs to another user); ERROR_INVALID_PARAMETER (87) means "no such
    process". Unknown failures are treated as alive, because refusing to reclaim
    is always safer than stealing a live lock.
    """
    try:
        import ctypes  # local import: only Windows needs it
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int,
                                         ctypes.c_uint32]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel32.OpenProcess(_LOCK_OWNER_QUERY, 0, int(pid))
        if handle:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
            return True
        return ctypes.get_last_error() == 5
    except Exception:  # noqa: BLE001 - a probe must never break the mutex
        return True


def _pid_alive(pid):
    """Best-effort "is this local pid still running?" (review SW-3)."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        return _win_pid_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _read_lock_owner(path):
    """The lock directory's owner.json map ({} when missing or unreadable)."""
    try:
        doc = json.loads((pathlib.Path(path) / "owner.json").read_text(
            encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _lock_owner_alive(owner):
    """True only when owner.json names this host and the pid is still running."""
    host = owner.get("host")
    if not isinstance(host, str) or host.strip().lower() != _LOCK_HOST:
        return False
    return _pid_alive(owner.get("pid"))


def _lock_is_stale(path, mtime, stale):
    """Decide whether an existing lock may be reclaimed (review SW-3).

    A same-host owner whose pid is provably alive is *never* reclaimed, however
    old the directory mtime is. Everyone else (cross-host owner, unreadable
    owner.json, dead pid) falls back to the mtime budget: liveness cannot be
    probed across a share, and a just-crashed process still needs the stale
    window so a crash does not trigger a stampede.
    """
    if _lock_owner_alive(_read_lock_owner(path)):
        return False
    return (time.time() - mtime) > stale


@contextlib.contextmanager
def lock(base_dir, name, timeout=None, stale_seconds=None):
    """Directory mutex under ``<base_dir>/.lock/<name>.lock``.

    Atomic ``os.mkdir`` acquisition, owner.json metadata (host/pid/nonce),
    exponential backoff with jitter, liveness-aware stale recovery by rename,
    LOCK_TIMEOUT (exit 3). Release and reclaim re-read the owner nonce, so a
    lock that was reclaimed by someone else is never deleted by its old holder.
    Always released in a ``finally`` block. Missing lock dir on release is fine.
    """
    base = pathlib.Path(base_dir)
    lock_root = base / ".lock"
    lock_root.mkdir(parents=True, exist_ok=True)
    path = lock_root / (name + ".lock")
    timeout = LOCK_TIMEOUT_SECONDS if timeout is None else float(timeout)
    stale = STALE_LOCK_SECONDS if stale_seconds is None else float(stale_seconds)
    deadline = time.monotonic() + timeout
    attempt = 0
    acquired = False
    owner = None
    while not acquired:
        try:
            os.mkdir(str(path))
            acquired = True
        except FileExistsError:
            try:
                mtime = path.stat().st_mtime
            except FileNotFoundError:
                continue
            if _lock_is_stale(path, mtime, stale):
                observed = _read_lock_owner(path)
                stale_name = lock_root / ("%s.lock.stale.%x.%s" % (
                    name, int(time.time()), secrets.token_hex(2)))
                renamed = False
                try:
                    os.rename(str(path), str(stale_name))
                    renamed = True
                except FileNotFoundError:
                    pass
                except OSError:
                    pass
                if renamed:
                    moved = _read_lock_owner(stale_name)
                    if ((moved.get("nonce") or observed.get("nonce"))
                            and moved.get("nonce") != observed.get("nonce")):
                        # We renamed a successor's fresh lock (it was
                        # re-acquired between our staleness check and the
                        # rename): put it back untouched instead of deleting
                        # someone else's mutex.
                        try:
                            if not path.exists():
                                os.rename(str(stale_name), str(path))
                        except OSError:
                            pass
                    else:
                        shutil.rmtree(str(stale_name), ignore_errors=True)
                # Fall through to the deadline check/backoff: a lock that keeps
                # racing back into existence must time out, not spin forever.
            if time.monotonic() >= deadline:
                raise SwarmError(
                    "LOCK_TIMEOUT",
                    "could not acquire '%s' lock within %ss" % (name, timeout),
                    EXIT_CONFLICT, {"lock": name, "timeout_seconds": timeout})
            delay = min(0.4, 0.05 * (2 ** attempt))
            attempt += 1
            time.sleep(delay + random.uniform(0.0, 0.02))
        except OSError as exc:
            raise SwarmError("LOCK_TIMEOUT",
                             "cannot create lock '%s': %s" % (name, exc),
                             EXIT_CONFLICT, {"lock": name})
    try:
        owner = {
            "pid": os.getpid(),
            "host": _LOCK_HOST,
            "nonce": secrets.token_hex(8),
            "agent_id": os.environ.get("AGENT_SWARM_AGENT", ""),
            "acquired_at": ts_str(),
        }
        try:
            (path / "owner.json").write_text(json_compact(owner), encoding="utf-8")
        except OSError:
            # Without owner.json we cannot prove ownership on release; leave the
            # directory for the stale sweep instead of risking a successor's
            # lock. (Writing owner.json in an acquired dir essentially never
            # fails; this is the conservative branch.)
            owner = None
        yield path
    finally:
        if acquired and owner is not None:
            current = _read_lock_owner(path)
            if current.get("nonce") == owner.get("nonce"):
                try:
                    (path / "owner.json").unlink()
                except OSError:
                    pass
                try:
                    os.rmdir(str(path))
                except OSError:
                    pass


# --------------------------------------------------------------------------- #
# Home and config
# --------------------------------------------------------------------------- #

def normalize_home_path(value):
    """Absolute home path for local drives, UNC paths and relative input.

    CONTRACT A16.1: ``\\\\server\\share\\dir`` and ``//server/share/dir`` are
    accepted; no symlink resolution is performed (a share mount is not a local
    canonical path, and resolving it would touch the network).
    """
    text = os.path.expanduser(str(value).strip())
    return pathlib.Path(os.path.abspath(text))


def _path_key(value):
    """Case/format-insensitive absolute key used ONLY for local containment checks."""
    return os.path.normcase(os.path.abspath(os.path.normpath(str(value))))


def _inside_skill_root(path):
    target = _path_key(path)
    root = _path_key(SKILL_ROOT)
    return target == root or target.startswith(root + os.sep)


def resolve_home(home=None):
    """Resolve the swarm home and return the absolute :class:`pathlib.Path`.

    Resolution order (CONTRACT A14/A16.1): explicit flag, ``AGENT_SWARM_HOME``,
    ``~/.agent-swarm.json`` ``{"home": ...}``, ``<cwd>/.agent-swarm`` only when
    that directory already exists, else ``~/.agent-swarm``. A home is never
    resolved inside the skill directory. UNC and mounted-share paths are
    accepted unchanged (no drive-letter assumption, no symlink resolution).
    """
    return resolve_home_detail(home)[0]


def resolve_home_detail(home=None):
    """Resolve the home; returns ``(absolute Path, source, hint)``.

    ``source`` is one of ``flag|env|config|cwd|default`` (CONTRACT A14).
    ``hint`` is a human-readable warning when a candidate inside the skill
    directory was rejected (empty string otherwise).
    """
    hint = ""
    source = "default"
    if home:
        path = normalize_home_path(home)
        source = "flag"
    else:
        env = os.environ.get("AGENT_SWARM_HOME")
        if env:
            path = normalize_home_path(env)
            source = "env"
        else:
            cfg_path = pathlib.Path.home() / ".agent-swarm.json"
            if cfg_path.is_file():
                try:
                    doc = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
                except (OSError, ValueError) as exc:
                    raise SwarmError(
                        "HOME_UNAVAILABLE",
                        "cannot read %s: %s" % (cfg_path, exc),
                        EXIT_NOT_FOUND, {"path": str(cfg_path)})
                if isinstance(doc, dict) and doc.get("home"):
                    path = normalize_home_path(doc["home"])
                    source = "config"
                else:
                    raise SwarmError(
                        "HOME_UNAVAILABLE",
                        "%s must be a JSON object with a non-empty 'home' field"
                        % cfg_path,
                        EXIT_NOT_FOUND, {"path": str(cfg_path)})
            else:
                cwd_candidate = normalize_home_path(
                    pathlib.Path.cwd() / ".agent-swarm")
                if cwd_candidate.is_dir():
                    path = cwd_candidate
                    source = "cwd"
                else:
                    path = normalize_home_path(
                        pathlib.Path.home() / ".agent-swarm")
                    source = "default"
    if _inside_skill_root(path):
        fallback = normalize_home_path(pathlib.Path.home() / ".agent-swarm")
        hint = ("swarm home %s is inside the skill directory %s; using %s "
                "instead (pass --home or set AGENT_SWARM_HOME)"
                % (path, SKILL_ROOT, fallback))
        path = fallback
        source = "default"
    return path, source, hint


def resolve_home_with_source(home=None):
    """Like :func:`resolve_home` but returns ``(absolute Path, source)``."""
    path, source, _hint = resolve_home_detail(home)
    return path, source


def ensure_home(home):
    home = pathlib.Path(home)
    (home / ".lock").mkdir(parents=True, exist_ok=True)
    (home / "projects").mkdir(parents=True, exist_ok=True)
    return home


def require_home(home):
    home = pathlib.Path(home)
    if not home.is_dir():
        raise SwarmError(
            "HOME_UNAVAILABLE",
            "swarm home does not exist: %s (fix: python scripts/init_swarm.py "
            "init --home %s)" % (home, home),
            EXIT_NOT_FOUND, {"home": str(home)})
    return home


def deep_merge(base, override):
    """Recursively merge ``override`` into a copy of ``base``."""
    if not isinstance(override, dict):
        return copy.deepcopy(override)
    out = copy.deepcopy(base) if isinstance(base, dict) else {}
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def config_get(config, dotted, default=None):
    node = config
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def load_config(home):
    """Load + validate the home config (defaults deep-merged underneath)."""
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    path = pathlib.Path(home) / "swarm.config.json"
    if path.is_file():
        doc = read_json(path)
        if not isinstance(doc, dict):
            raise SwarmError("SCHEMA_INVALID",
                             "%s must contain a JSON object" % path,
                             EXIT_USAGE, {"path": str(path)})
        cfg = deep_merge(cfg, doc)
    errors = validate_doc("config", cfg)
    if errors:
        raise SwarmError(
            "SCHEMA_INVALID",
            "swarm.config.json is invalid: %s" % "; ".join(errors[:5]),
            EXIT_USAGE, {"errors": errors, "path": str(path)})
    return cfg


def lock_timeout_of(config):
    try:
        return float(config_get(config, "defaults.lock_timeout_seconds",
                                LOCK_TIMEOUT_SECONDS))
    except (TypeError, ValueError):
        return LOCK_TIMEOUT_SECONDS


def stale_lock_of(config):
    try:
        return float(config_get(config, "defaults.stale_lock_seconds",
                                STALE_LOCK_SECONDS))
    except (TypeError, ValueError):
        return STALE_LOCK_SECONDS


# --------------------------------------------------------------------------- #
# Project paths
# --------------------------------------------------------------------------- #

def require_id(value, pattern, kind):
    """Validate an identifier before it is concatenated into a path (SW-2).

    ``Path(home)/"projects"/id`` silently discards the base when *id* is
    absolute (``C:/evil``, ``/evil``) and keeps ``..``, so an unvalidated id lets
    a caller read or write JSON outside the swarm home. Every path builder below
    runs the contract regex first and raises ``SEMANTIC_INVALID`` (exit 2)
    without touching the filesystem.
    """
    text = "" if value is None else str(value)
    if not pattern.match(text):
        raise SwarmError(
            "SEMANTIC_INVALID",
            "invalid %s id %r (expected %s)" % (kind, value, pattern.pattern),
            EXIT_USAGE,
            {"kind": kind, "id": value, "pattern": pattern.pattern})
    return text


def project_dir(home, project_id):
    return pathlib.Path(home) / "projects" / require_id(
        project_id, PROJECT_ID_RE, "project")


def project_json_path(pdir):
    return pathlib.Path(pdir) / "PROJECT.json"


def board_dir(pdir):
    return pathlib.Path(pdir) / "board"


def task_path(pdir, task_id):
    return (pathlib.Path(pdir) / "board" / "tasks"
            / (require_id(task_id, TASK_ID_RE, "task") + ".json"))


def claim_path(pdir, task_id):
    return (pathlib.Path(pdir) / "board" / "claims"
            / (require_id(task_id, TASK_ID_RE, "task") + ".json"))


def claim_history_path(pdir, task_id, claim_seq):
    return pathlib.Path(pdir) / "board" / "claims" / "history" / (
        "%s.%d.json" % (require_id(task_id, TASK_ID_RE, "task"),
                        int(claim_seq)))


def events_day_path(pdir, ts=None):
    ts = ts or ts_str()
    return pathlib.Path(pdir) / "board" / "events" / (day_of(ts) + ".jsonl")


def pheromone_dir(pdir):
    return pathlib.Path(pdir) / "board" / "pheromone"


def pheromone_path(pdir, signal_id):
    return pheromone_dir(pdir) / (require_id(
        signal_id, SIGNAL_ID_RE, "pheromone signal") + ".json")


def agent_path(pdir, agent_id):
    return (pathlib.Path(pdir) / "agents"
            / (require_id(agent_id, AGENT_ID_RE, "agent") + ".json"))


def decision_path(pdir, decision_id):
    return (pathlib.Path(pdir) / "decisions"
            / (require_id(decision_id, DECISION_ID_RE, "decision") + ".json"))


def delivery_path(pdir, delivery_id):
    return (pathlib.Path(pdir) / "delivery"
            / (require_id(delivery_id, DELIVERY_ID_RE, "delivery") + ".json"))


def handoff_path(pdir, task_id, seq):
    return pathlib.Path(pdir) / "handoffs" / ("%s.%03d.json" % (
        require_id(task_id, TASK_ID_RE, "task"), int(seq)))


def artifacts_dir(pdir):
    return pathlib.Path(pdir) / "artifacts"


def approvals_dir(pdir):
    """v1.4: project-level directory of human-approval requests."""
    return pathlib.Path(pdir) / "approvals"


def approval_path(pdir, task_id):
    """v1.4: ``approvals/<main task_id>.json`` (approval_id is ``AP-<task_id>``)."""
    return approvals_dir(pdir) / (require_id(task_id, TASK_ID_RE, "task")
                                  + ".json")


def ensure_project_dirs(pdir):
    created = []
    pdir = pathlib.Path(pdir)
    for rel in PROJECT_DIRS:
        target = pdir / rel
        target.mkdir(parents=True, exist_ok=True)
        created.append(target)
    return created


# --------------------------------------------------------------------------- #
# Identifiers
# --------------------------------------------------------------------------- #

def slugify(name, fallback="project"):
    """ASCII slug for a project name; non-ASCII names get a stable hash suffix.

    Review F-01: the old transform collapsed every non-ASCII name (Chinese,
    Cyrillic, ...) to the same literal ``"project"``, so two unrelated Chinese
    project names produced indistinguishable slugs. Callers that compared slugs
    to decide "same name" then silently merged unrelated projects. Now:

    * a name with ASCII alphanumerics keeps the historical ASCII slug;
    * a name with no ASCII but real (non-ASCII) alphanumerics gets
      ``<fallback>-<12 hex of sha256(normalized name)>`` — stable for the same
      name and different for different names;
    * a name with no alphanumerics at all still falls back to ``"project"``
      (kept for backward compatibility with the documented transform).
    """
    raw = unicodedata.normalize("NFKC", name or "").strip()
    value = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-")[:40]
    if value:
        return value
    if raw and any(char.isalnum() for char in raw):
        digest = hashlib.sha256(raw.lower().encode("utf-8")).hexdigest()[:12]
        return ("%s-%s" % (fallback, digest))[:40]
    return fallback


def new_project_id(name):
    return "P-%s-%s" % (slugify(name), secrets.token_hex(3))


def next_numeric_id(names, prefix):
    """``max(existing)+1`` for ids like ``PREFIX-007``."""
    pattern = re.compile(r"^" + re.escape(prefix) + r"-(\d+)")
    best = 0
    for name in names:
        match = pattern.match(pathlib.Path(str(name)).name)
        if match:
            best = max(best, int(match.group(1)))
    return best + 1


def _numeric_prefix(kind):
    try:
        return _PREFIX_KIND[kind]
    except KeyError:
        raise SwarmError("INTERNAL", "unknown numbered id kind: %r" % kind,
                         EXIT_INTERNAL)


def maximum_numeric_id(pdir, kind):
    pdir = pathlib.Path(pdir)
    prefix, _ = _numeric_prefix(kind)
    if kind == "task":
        directory, pattern = pdir / "board" / "tasks", "T-*.json"
    elif kind == "delivery":
        directory, pattern = pdir / "delivery", "DL-*.json"
    elif kind == "decision":
        directory, pattern = pdir / "decisions", "D-*.json"
    elif kind == "pheromone":
        directory, pattern = pheromone_dir(pdir), "PH-*.json"
    elif kind == "handoff":
        directory, pattern = pdir / "handoffs", "*.json"
    else:  # pragma: no cover - guarded by _numeric_prefix
        return 0
    if not directory.is_dir():
        return 0
    names = [p.name for p in directory.glob(pattern) if p.is_file()]
    if kind == "handoff":
        best = 0
        for name in names:
            stem = name[:-5] if name.endswith(".json") else name
            tail = stem.rsplit(".", 1)[-1]
            if tail.isdigit():
                best = max(best, int(tail))
        return best
    return max(0, next_numeric_id(names, prefix) - 1)


def allocate_numbered(pdir, kind, build_doc, path_fn=None):
    """Allocate ``kind`` numeric id and create the file with O_EXCL.

    The caller MUST hold the project lock. ``build_doc(id_string)`` returns the
    document; ``path_fn(id_string, doc)`` returns the target path (defaults to
    the standard path for the kind). Retries up to 20 times on a race.
    """
    prefix, digits = _numeric_prefix(kind)
    if path_fn is None:
        def path_fn(id_string, doc):
            if kind == "task":
                return task_path(pdir, id_string)
            if kind == "delivery":
                return delivery_path(pdir, id_string)
            if kind == "decision":
                return decision_path(pdir, id_string)
            if kind == "pheromone":
                return pheromone_path(pdir, id_string)
            raise SwarmError("INTERNAL", "path_fn required for kind %s" % kind,
                             EXIT_INTERNAL)
    for _ in range(20):
        number = maximum_numeric_id(pdir, kind) + 1
        id_string = "%s-%0*d" % (prefix, digits, number)
        doc = build_doc(id_string)
        try:
            create_json_exclusive(path_fn(id_string, doc), doc)
            return doc
        except FileExistsError:
            continue
    raise SwarmError("INTERNAL",
                     "could not allocate a %s id after 20 attempts" % kind,
                     EXIT_INTERNAL)


def _live_claim_seq(live):
    """``claim_seq`` of the live claim file, or 0 when it is not there.

    Review SW-4: a corrupt live claim must never be swallowed — silently
    treating it as 0 reuses a fencing seq, which is exactly the ambiguity
    fencing is meant to rule out. Only the benign "claimed then released while
    we were looking" race (NOT_FOUND) falls back to the history maximum; any
    other read/parse error propagates so the caller can repair the claim file.
    """
    try:
        doc = read_json(live)
    except SwarmError as exc:
        if exc.code == "NOT_FOUND":
            return 0
        raise
    value = doc.get("claim_seq") if isinstance(doc, dict) else None
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        raise SwarmError(
            "SCHEMA_INVALID",
            "live claim %s has an invalid claim_seq %r; refusing to reuse a "
            "fencing sequence - repair or remove the claim file" % (live, value),
            EXIT_USAGE, {"path": str(live), "claim_seq": value})


def next_claim_seq(pdir, task_id):
    """Next claim_seq for a task (max of history + live) + 1. Project lock held."""
    history_dir = pathlib.Path(pdir) / "board" / "claims" / "history"
    best = 0
    if history_dir.is_dir():
        pattern = re.compile(r"^" + re.escape(task_id) + r"\.(\d+)\.json$")
        for entry in history_dir.iterdir():
            match = pattern.match(entry.name)
            if match:
                best = max(best, int(match.group(1)))
    live = claim_path(pdir, task_id)
    if live.is_file():
        best = max(best, _live_claim_seq(live))
    return best + 1


def event_id(ts=None):
    ts = ts or ts_str()
    return "E-%s-%s" % (basic_ts(ts), secrets.token_hex(2))


def new_fencing_token(claim_seq):
    """Fencing token for a claim: ``<claim_seq>-<8hex>`` (CONTRACT section 3)."""
    return "%d-%s" % (int(claim_seq), secrets.token_hex(4))


def handoff_seq_for_task(pdir, task_id):
    """Next per-task handoff_seq (A7) = max existing seq for that task + 1."""
    directory = pathlib.Path(pdir) / "handoffs"
    best = 0
    if directory.is_dir():
        pattern = re.compile(r"^" + re.escape(task_id) + r"\.(\d+)\.json$")
        for entry in directory.iterdir():
            match = pattern.match(entry.name)
            if match:
                best = max(best, int(match.group(1)))
    return best + 1


def maximum_handoff_id(pdir):
    """Largest numeric part of all handoff ids (project-wide, A7)."""
    best = 0
    for doc in all_handoffs(pdir):
        value = doc.get("handoff_id") or ""
        match = re.match(r"^H-(\d+)$", value)
        if match:
            best = max(best, int(match.group(1)))
    return best


def allocate_handoff(pdir, task_id, build_doc):
    """Allocate a project-wide H-### id and a per-task seq file with O_EXCL.

    The caller MUST hold the project lock. ``build_doc(handoff_id, seq)``
    returns the document. Returns ``(doc, seq, path)``.
    """
    for _ in range(20):
        number = maximum_handoff_id(pdir) + 1
        seq = handoff_seq_for_task(pdir, task_id)
        handoff_id = "H-%03d" % number
        doc = build_doc(handoff_id, seq)
        path = handoff_path(pdir, task_id, seq)
        try:
            create_json_exclusive(path, doc)
            return doc, seq, path
        except FileExistsError:
            continue
    raise SwarmError("INTERNAL",
                     "could not allocate a handoff id after 20 attempts",
                     EXIT_INTERNAL)


# --------------------------------------------------------------------------- #
# JSON Schema subset validator (CONTRACT section 9)
# --------------------------------------------------------------------------- #

def load_schema(name):
    """Load ``schemas/<name>.schema.json``; missing schema -> INTERNAL (exit 6)."""
    clean = str(name)
    if clean.endswith(".schema.json"):
        clean = clean[: -len(".schema.json")]
    elif clean.endswith(".json"):
        clean = clean[: -len(".json")]
    path = SCHEMAS_DIR / (clean + ".schema.json")
    if not path.is_file():
        raise SwarmError(
            "INTERNAL",
            "schema file missing: %s (the skill package is incomplete; schemas/ "
            "must contain %s.schema.json)" % (path, clean),
            EXIT_INTERNAL, {"schema": clean, "path": str(path)})
    return read_json(path)


def _json_type_name(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _matches_type(value, expected):
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "null":
        return value is None
    return True


def _resolve_ref(schema, ref):
    if not isinstance(ref, str) or not ref.startswith("#/"):
        raise SwarmError("INTERNAL",
                         "unsupported $ref (only local #/... refs): %r" % (ref,),
                         EXIT_INTERNAL)
    node = schema
    for part in ref[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or part not in node:
            raise SwarmError("INTERNAL",
                             "unresolvable $ref: %s" % ref, EXIT_INTERNAL)
        node = node[part]
    return node


def _is_datetime(value):
    if not isinstance(value, str) or not TS_RE.match(value):
        return False
    try:
        parse_ts(value)
        return True
    except ValueError:
        return False


def _validate_schema(schema, value, path, root):
    if not isinstance(schema, dict):
        return []
    errors = []
    ref = schema.get("$ref")
    if ref:
        errors.extend(_validate_schema(_resolve_ref(root, ref), value, path, root))

    expected = schema.get("type")
    if expected is not None:
        types = expected if isinstance(expected, list) else [expected]
        if not any(_matches_type(value, item) for item in types):
            errors.append("%s: expected type %s, got %s"
                          % (path, "/".join(types), _json_type_name(value)))
            return errors

    if "enum" in schema and value not in schema["enum"]:
        errors.append("%s: value %r is not one of %r"
                      % (path, value, schema["enum"]))
    if "const" in schema and value != schema["const"]:
        errors.append("%s: value %r is not const %r"
                      % (path, value, schema["const"]))

    if "allOf" in schema:
        for item in schema["allOf"] or []:
            errors.extend(_validate_schema(item, value, path, root))
    if "anyOf" in schema:
        subs = schema["anyOf"] or []
        if subs and not any(not _validate_schema(item, value, path, root)
                            for item in subs):
            errors.append("%s: does not match any of the anyOf schemas" % path)
    if "oneOf" in schema:
        subs = schema["oneOf"] or []
        matches = sum(1 for item in subs
                      if not _validate_schema(item, value, path, root))
        if matches != 1:
            errors.append("%s: oneOf matched %d schemas, expected exactly 1"
                          % (path, matches))

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append("%s: %r < minimum %r" % (path, value, schema["minimum"]))
        if "maximum" in schema and value > schema["maximum"]:
            errors.append("%s: %r > maximum %r" % (path, value, schema["maximum"]))
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            errors.append("%s: %r <= exclusiveMinimum %r"
                          % (path, value, schema["exclusiveMinimum"]))
        if "exclusiveMaximum" in schema and value >= schema["exclusiveMaximum"]:
            errors.append("%s: %r >= exclusiveMaximum %r"
                          % (path, value, schema["exclusiveMaximum"]))

    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append("%s: string shorter than minLength %r"
                          % (path, schema["minLength"]))
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append("%s: string longer than maxLength %r"
                          % (path, schema["maxLength"]))
        pattern = schema.get("pattern")
        if pattern is not None:
            try:
                if re.search(pattern, value) is None:
                    errors.append("%s: string does not match pattern %r"
                                  % (path, pattern))
            except re.error as exc:
                errors.append("%s: schema pattern %r is invalid: %s"
                              % (path, pattern, exc))
        if schema.get("format") == "date-time" and not _is_datetime(value):
            errors.append("%s: expected RFC3339 UTC date-time, got %r"
                          % (path, value))

    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append("%s: fewer than minItems %r"
                          % (path, schema["minItems"]))
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append("%s: more than maxItems %r"
                          % (path, schema["maxItems"]))
        if schema.get("uniqueItems"):
            seen = []
            for index, item in enumerate(value):
                key = json_compact(item)
                if key in seen:
                    errors.append("%s[%d]: duplicate items not allowed"
                                  % (path, index))
                else:
                    seen.append(key)
        items = schema.get("items")
        if isinstance(items, dict):
            for index, item in enumerate(value):
                errors.extend(_validate_schema(items, item,
                                               "%s[%d]" % (path, index), root))
        elif isinstance(items, list):
            for index, item in enumerate(value):
                if index < len(items):
                    errors.extend(_validate_schema(items[index], item,
                                                   "%s[%d]" % (path, index), root))

    if isinstance(value, dict):
        required = schema.get("required") or []
        for key in required:
            if key not in value:
                errors.append("%s: missing required property %r" % (path, key))
        properties = schema.get("properties") or {}
        for key, item in value.items():
            if key in properties:
                errors.extend(_validate_schema(properties[key], item,
                                               "%s.%s" % (path, key), root))
        additional = schema.get("additionalProperties", True)
        extras = [key for key in value if key not in properties]
        if additional is False:
            for key in extras:
                errors.append("%s: additional property %r is not allowed"
                              % (path, key))
        elif isinstance(additional, dict):
            for key in extras:
                errors.extend(_validate_schema(additional, value[key],
                                               "%s.%s" % (path, key), root))
    return errors


def validate_instance(schema, doc):
    """Validate ``doc`` against a schema dict; returns list of error strings."""
    return _validate_schema(schema, doc, "$", schema)


def validate_doc(name, doc):
    """Validate a document against ``schemas/<name>.schema.json``."""
    return validate_instance(load_schema(name), doc)


def validate_pointer(name, pointer, doc):
    """Validate ``doc`` against a sub-schema selected by a JSON pointer.

    ``$ref`` values inside the sub-schema are resolved against the full root
    schema (e.g. ``validate_pointer("project", "/definitions/goal", goal)``).
    """
    root = load_schema(name)
    node = root
    for part in str(pointer).strip("/").split("/"):
        if not part:
            continue
        part = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or part not in node:
            raise SwarmError("INTERNAL",
                             "schema pointer %r not found in %s" % (pointer, name),
                             EXIT_INTERNAL, {"schema": name, "pointer": pointer})
        node = node[part]
    return _validate_schema(node, doc, "$", root)


# --------------------------------------------------------------------------- #
# Hashing and text similarity
# --------------------------------------------------------------------------- #

def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_text(text):
    return sha256_bytes(text.encode("utf-8"))


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalize_text(value):
    return re.sub(r"\s+", " ", (value or "").lower()).strip()


# --------------------------------------------------------------------------- #
# Deterministic goal identity (CONTRACT A15.1 / A17.1)
# --------------------------------------------------------------------------- #

def normalize_goal(text):
    """A17.1: wrapper/prefix and path-separator tolerant goal normalization.

    Review F-02: the invocation-prefix strip ran *before* ``\\`` -> ``/``, so
    ``\\agent-swarm: X`` became ``/agent-swarm: x`` (never stripped) while
    ``/agent-swarm: X`` normalized to ``x`` — one goal, two identities, two
    projects. Separators are now unified first, and the wrapper prefix accepts
    an optional leading slash and the ``用/应用 … 执行：`` forms, so every
    documented invocation wrapper collapses to the bare goal.
    """
    normalized = unicodedata.normalize("NFKC", text or "").strip().lower()
    normalized = normalized.replace("\\", "/")
    normalized = re.sub(r"/+", "/", normalized)
    for _ in range(2):  # tolerate a nested wrapper ("用 … 执行：/agent-swarm X")
        # "/agent-swarm X", "\agent-swarm: X", "agent-swarm X" -> "x"
        normalized = re.sub(r"^\s*/?\s*agent-swarm\b\s*[:：]?\s*", "", normalized)
        # "用 agent-swarm 执行：X" / "应用agent-swarm 执行：X" -> "x"
        normalized = re.sub(
            r"^\s*(?:请\s*)?(?:用|应用)\s*agent-swarm\s*执行\s*[:：]?\s*",
            "", normalized)
    normalized = re.sub(r"\s+", " ", normalized)
    return normalized.strip(TRAILING_GOAL_PUNCT)


def goal_similarity(left, right):
    """difflib ratio over normalized goal text (A17.2)."""
    return difflib.SequenceMatcher(None, normalize_goal(left),
                                   normalize_goal(right)).ratio()


# A product/batch code such as ``06110102`` is a stable identity anchor: the
# same product may be described as "06110102折叠沙发床抖音带货视频" by one client
# and with a long paragraph by another. 6-10 consecutive digits (not embedded
# in a larger number) avoids matching years like 2026.
GOAL_CODE_RE = re.compile(r"(?<![0-9])([0-9]{6,10})(?![0-9])")


def goal_product_codes(text):
    """Numeric product/batch codes carried by a goal text (identity anchors)."""
    return set(GOAL_CODE_RE.findall(normalize_goal(text)))


def _goal_compact(text):
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", normalize_goal(text))


def goal_containment(short_text, long_text):
    """Fraction of *short_text* character bigrams present in *long_text*.

    1.0 means every adjacent character pair of the short goal appears in the
    long one. Used only together with a shared product code: pure containment
    is too permissive for generic one-liners.
    """
    a = _goal_compact(short_text)
    b = _goal_compact(long_text)
    if len(a) < 2:
        return 0.0
    grams = {a[i:i + 2] for i in range(len(a) - 1)}
    if not grams:
        return 0.0
    return len(grams & {b[i:i + 2] for i in range(len(b) - 1)}) / float(len(grams))


def goal_code_match(left, right, min_containment=0.5):
    """Whether two goal texts describe the same work via a shared product code.

    Returns ``(shared_codes, containment)``; ``shared_codes`` empty means no
    match. Requires at least one shared 6-10 digit code AND that at least half
    of the shorter description's bigrams appear in the longer one, so two
    unrelated goals that merely mention the same date code do not merge.
    """
    left_codes = goal_product_codes(left)
    right_codes = goal_product_codes(right)
    shared = left_codes & right_codes
    if not shared:
        return set(), 0.0
    left_norm = normalize_goal(left)
    right_norm = normalize_goal(right)
    if len(left_norm) <= len(right_norm):
        score = goal_containment(left, right)
    else:
        score = goal_containment(right, left)
    if score < min_containment:
        return set(), score
    return shared, score


def goal_key(text):
    """Deterministic 16-hex identity of a goal text (A15.1)."""
    return hashlib.sha256(normalize_goal(text).encode("utf-8")).hexdigest()[:16]


def deterministic_project_id(text):
    """``P-goal-<goal_key[:12]>`` for one-command entry (A15.1)."""
    return "P-goal-" + goal_key(text)[:12]


def derive_goal_name(text):
    """Project name from the first non-empty line (A15.1): <=80 chars."""
    for line in (text or "").splitlines():
        collapsed = re.sub(r"\s+", " ", line).strip()
        collapsed = collapsed.rstrip(TRAILING_GOAL_PUNCT).strip()
        if collapsed:
            return collapsed[:80].strip() or "swarm goal"
    return "swarm goal"


def tokens(value):
    words = re.findall(r"[a-z0-9]+", normalize_text(value))
    return set(word for word in words
               if len(word) >= 4 and word not in STOPWORDS)


def text_similarity(a, b):
    return difflib.SequenceMatcher(None, normalize_text(a),
                                   normalize_text(b)).ratio()


def jaccard(a, b):
    a, b = set(a), set(b)
    if not a and not b:
        return 1.0
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def keyword_overlap(a, b):
    ta, tb = tokens(a), tokens(b)
    if not ta and not tb:
        return 0.0
    return jaccard(ta, tb)


def goal_match_score(goal_text, deliverables, project_doc):
    """Discovery matching score (CONTRACT 7.3) for one project."""
    goal = project_doc.get("goal") or {}
    statement = goal.get("statement") or ""
    sim = text_similarity(goal_text, statement)
    ta, tb = tokens(goal_text), tokens(statement)
    keyword = jaccard(ta, tb) if (ta or tb) else 0.0
    mine = set(normalize_text(item) for item in (deliverables or []))
    theirs = set(normalize_text(item) for item in (goal.get("deliverables") or []))
    deliverable_overlap = jaccard(mine, theirs)
    score = 0.5 * sim + 0.3 * keyword + 0.2 * deliverable_overlap
    matched = sorted(ta & tb)[:10]
    return {
        "score": round(score, 6),
        "text_similarity": round(sim, 6),
        "keyword_overlap": round(keyword, 6),
        "deliverable_overlap": round(deliverable_overlap, 6),
        "matched_terms": matched,
    }


def _normalized_set(items):
    return set(normalize_text(item) for item in (items or []))


def task_similarity(candidate, new_task):
    left = "%s | %s" % (candidate.get("title") or "", candidate.get("objective") or "")
    right = "%s | %s" % (new_task.get("title") or "", new_task.get("objective") or "")
    sim = text_similarity(left, right)
    outputs = jaccard(_normalized_set(candidate.get("outputs")),
                      _normalized_set(new_task.get("outputs")))
    return min(1.0, 0.6 * sim + 0.4 * outputs)


INDEPENDENT_VERIFICATION_RE = re.compile(
    r"independent|verify|verification|复核|独立验证|独立校验|独立复核", re.IGNORECASE)


def dedup_relation(candidate, new_task):
    """Classify the relation of ``new_task`` to ``candidate`` (CONTRACT 7.4)."""
    text = "%s %s" % (new_task.get("title") or "", new_task.get("objective") or "")
    if INDEPENDENT_VERIFICATION_RE.search(text):
        return "independent_verification"
    same_outputs = (_normalized_set(candidate.get("outputs"))
                    == _normalized_set(new_task.get("outputs")))
    if same_outputs and bool(candidate.get("outputs")):
        return "duplicate_of"
    if normalize_text(candidate.get("objective") or "") == normalize_text(
            new_task.get("objective") or ""):
        return "partial_overlap"
    return "related"


# --------------------------------------------------------------------------- #
# Pheromone decay and scoring
# --------------------------------------------------------------------------- #

def clamp(value, low, high):
    return max(low, min(high, value))


def decay_strength(p0, lam, created_at, now=None):
    """``clamp(p0 * exp(-lambda * age_days), 0, 1)`` (CONTRACT 8.3)."""
    now = now or now_utc()
    try:
        p0 = float(p0)
        lam = float(lam)
    except (TypeError, ValueError):
        return 0.0
    days = age_days(created_at, now)
    try:
        value = p0 * math.exp(-lam * days)
    except OverflowError:
        value = 0.0
    return clamp(value, 0.0, 1.0)


def signal_strength(signal, now=None):
    return decay_strength(signal.get("p0"), signal.get("lambda"),
                          signal.get("created_at"), now)


def compute_components(task, agent_doc, now=None):
    """Normalized scoring components C, P, U, R, K, L (CONTRACT 8.1)."""
    now = now or now_utc()
    agent_doc = agent_doc or {}
    required = task.get("required_capabilities") or []
    capabilities = set(agent_doc.get("capabilities") or [])
    coverage = 1.0 if not required else len(set(required) & capabilities) / len(required)
    priority = clamp(float(task.get("priority") or 0) / 100.0, 0.0, 1.0)
    deadline = task.get("deadline")
    if deadline:
        hours_until = (parse_ts(deadline) - now).total_seconds() / 3600.0
        urgency = clamp((168.0 - hours_until) / 168.0, 0.0, 1.0)
    else:
        urgency = clamp(hours_since(task.get("created_at") or ts_str(), now)
                        / 168.0, 0.0, 1.0) * 0.5
    benefit = clamp(float(task.get("benefit") if task.get("benefit") is not None
                          else 50) / 100.0, 0.0, 1.0)
    cost = clamp(float(task.get("estimated_cost") or 0) / 10.0, 0.0, 1.0)
    max_concurrency = max(int(agent_doc.get("max_concurrency") or 1), 1)
    load = clamp(len(agent_doc.get("current_tasks") or []) / float(max_concurrency),
                 0.0, 1.0)
    return {
        "capability": coverage,
        "priority": priority,
        "urgency": urgency,
        "benefit": benefit,
        "cost": cost,
        "load": load,
        "capability_coverage": coverage,
    }


def normalize_score(base, weights):
    """Normalize a weighted score by ``sum(weights)`` (CONTRACT 8.1)."""
    total = sum(float(weights.get(key) or 0) for key in
                ("capability", "priority", "urgency", "benefit", "cost", "load"))
    if total <= 0:
        return float(base)
    return float(base) / total


def pheromone_boost(task, signals, config, now=None):
    """Sum of matching decayed strengths with sign, clamped to max_boost."""
    now = now or now_utc()
    try:
        max_boost = float(config_get(config, "pheromone.max_boost", 0.15))
    except (TypeError, ValueError):
        max_boost = 0.15
    required = set(task.get("required_capabilities") or [])
    task_id = task.get("task_id")
    total = 0.0
    matched = []
    for signal in signals or []:
        tag_match = bool(set(signal.get("capability_tags") or []) & required)
        id_match = task_id is not None and task_id in (signal.get("task_ids") or [])
        if not (tag_match or id_match):
            continue
        strength = signal_strength(signal, now)
        sign = -1.0 if signal.get("kind") == "failure_path" else 1.0
        total += sign * strength
        matched.append({
            "signal_id": signal.get("signal_id"),
            "kind": signal.get("kind"),
            "strength": round(strength, 6),
            "sign": int(sign),
            "matched_by": "capability" if tag_match else "task",
        })
    return clamp(total, -max_boost, max_boost), matched


def score_task(task, agent_doc, project, config, signals=None, now=None):
    """Full explainable score for one task (CONTRACT 8.1/8.3)."""
    now = now or now_utc()
    weights = copy.deepcopy(
        config_get(config, "defaults.score_weights",
                   DEFAULT_CONFIG["defaults"]["score_weights"]))
    components = compute_components(task, agent_doc, now)
    base = (
        components["capability"] * float(weights["capability"])
        + components["priority"] * float(weights["priority"])
        + components["urgency"] * float(weights["urgency"])
        + components["benefit"] * float(weights["benefit"])
        - components["cost"] * float(weights["cost"])
        - components["load"] * float(weights["load"])
    )
    score = normalize_score(base, weights)
    boost, matched = pheromone_boost(task, signals, config, now)
    return {
        "components": {key: round(value, 6) for key, value in components.items()},
        "weights": weights,
        "base": round(base, 6),
        "score": round(score, 6),
        "pheromone_boost": round(boost, 6),
        "pheromone_signals": matched,
        "final": round(clamp(score + boost, -1.0, 1.0), 6),
        "capability_coverage": round(components["capability_coverage"], 6),
    }


def exploration_ratio(project, config, override=None):
    if override is not None:
        return clamp(float(override), 0.0, 1.0)
    ratios = config_get(config, "exploration.phase_ratios", {}) or {}
    phase = (project or {}).get("phase") or "discovery"
    try:
        return clamp(float(ratios.get(phase, 0.25)), 0.0, 1.0)
    except (TypeError, ValueError):
        return 0.25


def is_exploration_candidate(task, components):
    if float(components.get("capability_coverage") or 0.0) < 0.5:
        return True
    if task.get("type") in ("verification", "research"):
        return True
    if "explore" in (task.get("tags") or []):
        return True
    return False


# --------------------------------------------------------------------------- #
# Documents: project, tasks, agents, claims
# --------------------------------------------------------------------------- #

def load_project(home, project_id, validate=False):
    pdir = project_dir(home, project_id)
    path = project_json_path(pdir)
    if not path.is_file():
        raise SwarmError("PROJECT_NOT_FOUND",
                         "project %r not found under %s" % (project_id, home),
                         EXIT_NOT_FOUND,
                         {"project_id": project_id, "home": str(home)})
    doc = read_json(path)
    if validate:
        errors = validate_doc("project", doc)
        if errors:
            raise SwarmError("SCHEMA_INVALID",
                             "PROJECT.json is invalid: %s" % "; ".join(errors[:5]),
                             EXIT_USAGE, {"errors": errors})
    return doc


def read_task(pdir, task_id):
    path = task_path(pdir, task_id)
    if not path.is_file():
        raise SwarmError("TASK_NOT_FOUND", "task %r not found" % task_id,
                         EXIT_NOT_FOUND, {"task_id": task_id})
    return read_json(path)


def _load_dir(dir_path, pattern):
    directory = pathlib.Path(dir_path)
    if not directory.is_dir():
        return []
    docs = []
    for path in sorted(directory.glob(pattern)):
        if path.is_file():
            try:
                docs.append(read_json(path))
            except SwarmError:
                raise
    return docs


def all_tasks(pdir):
    return _load_dir(pathlib.Path(pdir) / "board" / "tasks", "T-*.json")


def task_atomicity_problems(task):
    """v1.5: reasons why *task* is not an atomic, independently claimable unit.

    Empty list means the task looks atomic. The rules are deliberately
    mechanical so create/update can enforce them and lint can report drift.
    """
    problems = []
    criteria = task.get("acceptance_criteria") or []
    if len(criteria) > MAX_TASK_ACCEPTANCE_CRITERIA:
        problems.append(
            "acceptance_criteria=%d exceeds %d; split the task or keep one "
            "verifiable outcome" % (len(criteria), MAX_TASK_ACCEPTANCE_CRITERIA))
    outputs = task.get("outputs") or []
    if len(outputs) > MAX_TASK_OUTPUTS:
        problems.append(
            "outputs=%d exceeds %d; a task should produce one small set of "
            "artifacts" % (len(outputs), MAX_TASK_OUTPUTS))
    try:
        cost = int(task.get("estimated_cost") or 0)
    except (TypeError, ValueError):
        cost = 0
    if cost > MAX_TASK_ESTIMATED_COST:
        problems.append(
            "estimated_cost=%d exceeds %d; a large task must be split before "
            "it is published" % (cost, MAX_TASK_ESTIMATED_COST))
    objective = str(task.get("objective") or "")
    if len(objective) > MAX_TASK_OBJECTIVE_CHARS:
        problems.append(
            "objective is %d chars (> %d); describe one action and move the "
            "rest into child tasks" % (len(objective), MAX_TASK_OBJECTIVE_CHARS))
    text = (str(task.get("title") or "") + "\n" + objective).lower()
    for marker in TASK_CHAIN_MARKERS:
        if marker.lower() in text:
            problems.append(
                "title/objective chains multiple steps (%r); split it into "
                "independent tasks" % marker.strip())
            break
    return problems


def all_deliveries(pdir):
    return _load_dir(pathlib.Path(pdir) / "delivery", "DL-*.json")


def all_agents(pdir):
    return _load_dir(pathlib.Path(pdir) / "agents", "A-*.json")


def all_decisions(pdir):
    return _load_dir(pathlib.Path(pdir) / "decisions", "D-*.json")


def all_handoffs(pdir):
    return _load_dir(pathlib.Path(pdir) / "handoffs", "*.json")


def all_pheromone_signals(pdir):
    return _load_dir(pheromone_dir(pdir), "PH-*.json")


def live_claims(pdir):
    return _load_dir(pathlib.Path(pdir) / "board" / "claims", "*.json")


def count_tasks_by_status(tasks):
    counts = {status: 0 for status in TASK_STATUSES}
    for task in tasks:
        status = task.get("status")
        counts[status] = counts.get(status, 0) + 1
    return counts


def same_client(left, right) -> bool:
    """两个客户端名是否指同一个客户端（claude_code == claude-code）。

    客户端自报与配置 id 的下划线/连字符写法不同；任何「按客户端名比较」的地方
    都必须用这个函数，否则会漏判（实测 broker 的入群判定因此失效）。
    """
    return normalize_client(left) == normalize_client(right)


def require_not_aborted(project: dict, action: str = "work") -> None:
    """终止项目（election aborted）不允许再建任务/认领/规划。

    实测 quorum_failed 后仅剩的客户端继续建了 9 个任务并执行完 —— 终止必须
    对所有入口生效（enter / validate_task create / claim_task claim）。
    """
    election_state = project.get("election") if isinstance(project, dict) else None
    phase = (election_state or {}).get("phase")
    if phase == "aborted":
        raise SwarmError(
            "PROJECT_ABORTED",
            "project was aborted by election (%s); %s is blocked until the user "
            "resumes it with: python scripts/discover_project.py update "
            "--status active --force --reason <why>"
            % (project.get("paused_reason") or "quorum not reached", action),
            EXIT_CONFLICT,
            {"project_id": project.get("project_id"), "phase": phase,
             "abort_reason": project.get("paused_reason")})


def project_summary(pdir):
    """Counts and health snapshot used by show/list/status."""
    pdir = pathlib.Path(pdir)
    tasks = all_tasks(pdir)
    claims = live_claims(pdir)
    deliveries = all_deliveries(pdir)
    agents = all_agents(pdir)
    now = now_utc()
    stale = []
    for claim in claims:
        try:
            if parse_ts(claim.get("lease_until")) <= now:
                stale.append(claim.get("task_id"))
        except ValueError:
            stale.append(claim.get("task_id"))
    counts = count_tasks_by_status(tasks)
    return {
        "tasks": len(tasks),
        "tasks_by_status": counts,
        "open_tasks": sum(counts.get(s, 0) for s in
                          ("proposed", "ready", "claimed", "in_progress",
                           "review", "blocked", "failed", "needs_approval")),
        "blocked": counts.get("blocked", 0),
        "open_claims": len(claims),
        "stale_leases": sorted(set(stale)),
        "agents": len(agents),
        "deliveries": len(deliveries),
        "decisions": len(all_decisions(pdir)),
        "handoffs": len(all_handoffs(pdir)),
        "pheromone": len(all_pheromone_signals(pdir)),
        "events": len(read_event_files(pdir)),
        "last_event_at": last_event_at(pdir),
    }


def last_event_at(pdir):
    events_dir = pathlib.Path(pdir) / "board" / "events"
    if not events_dir.is_dir():
        return None
    files = sorted(events_dir.glob("*.jsonl"))
    for path in reversed(files):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in reversed(lines):
            line = line.strip()
            if not line:
                continue
            try:
                doc = json.loads(line)
            except ValueError:
                continue
            if isinstance(doc, dict) and doc.get("ts"):
                return doc["ts"]
    return None


def read_agent(pdir, agent_id):
    path = agent_path(pdir, agent_id)
    if not path.is_file():
        return None
    return read_json(path)


# 客户端自报名字的别名：大小写/产品名不同也要归到契约 client 上。
# 实测：agy（Antigravity CLI）自报的名字不是字面 "agy"，被 normalize_client 压成
# "other"，导致派发侧按目标 client 校验一直 JOIN_TIMEOUT（其实它 2 秒就入群了）。
CLIENT_ALIASES = {
    "agy": "agy",
    "antigravity": "agy",
    "anti-gravity": "agy",
    "anti_gravity": "agy",
    "antigravity-cli": "agy",
    "agy-cli": "agy",
}


def normalize_client(client):
    """Map an arbitrary --client value onto the contract client enum.

    统一成规范写法：``claude_code`` 与 ``claude-code`` 是同一台机器，落盘/事件一律用
    ``claude-code``，否则面板、计票、参与者表里会出现两个「人」（已实测踩坑）。
    """
    raw = str(client or "").strip().lower()
    if not raw:
        return "other"
    raw = CLIENT_ALIASES.get(raw, raw)
    # 已知客户端的下划线/连字符写法归一到连字符（契约里两种都列了，但语义相同）
    dashed = raw.replace("_", "-")
    if dashed in CLIENTS:
        return dashed
    if raw in CLIENTS:
        return raw
    return "other"


def normalize_agent_id(value):
    """把外部传入的 agent id 规范成小写（契约要求 A-<client>-<slug>）。

    保留开头的 ``A-`` 大写（契约就是大写 A 前缀），只把后面部分小写：
    ``A-pi-DESKTOP-5MIDA13`` → ``A-pi-desktop-5mida13``。
    结构非法仍由 _validate_agent_fields 拒绝。
    """
    if not value:
        return value
    raw = str(value).strip()
    if raw[:2].lower() == "a-":
        return "A-" + raw[2:].lower()
    return raw.lower()


def _validate_agent_fields(agent_id, client, capabilities):
    if not AGENT_ID_RE.match(agent_id or ""):
        raise SwarmError("SEMANTIC_INVALID",
                         "invalid agent id %r (expected A-<client>-<slug>)" % agent_id,
                         EXIT_USAGE, {"agent_id": agent_id})
    if client not in CLIENTS:
        raise SwarmError("SEMANTIC_INVALID",
                         "invalid client %r (allowed: %s)"
                         % (client, ", ".join(CLIENTS)),
                         EXIT_USAGE, {"client": client})
    if capabilities:
        bad = [cap for cap in capabilities if cap not in CAPABILITIES]
        if bad:
            raise SwarmError("SEMANTIC_INVALID",
                             "invalid capabilities: %s (allowed: %s)"
                             % (", ".join(bad), ", ".join(CAPABILITIES)),
                             EXIT_USAGE, {"capabilities": bad})


def agent_role(agent_doc):
    """A18.1: metadata.role, defaulting to coordinator."""
    metadata = (agent_doc or {}).get("metadata") or {}
    return metadata.get("role") or "coordinator"


def derive_client_slot(agent_id):
    """A18.1: worker slot from ``A-<client>-<host>-w<N>`` (or None)."""
    match = re.search(r"-w([0-9]{1,2})$", str(agent_id or ""))
    return int(match.group(1)) if match else None


def max_agents_per_client(config, client=None):
    # 策略 C：每客户端容量覆盖 defaults.client_capacity.<client>（CLI 弹性扩到 hard_cap）。
    # 无覆盖时回退全局 defaults.max_agents_per_client（默认 4），完全向后兼容。
    if client:
        override = config_get(config, "defaults.client_capacity.%s" % normalize_client(client), None)
        if override is not None:
            try:
                return max(1, int(override))
            except (TypeError, ValueError):
                pass
    try:
        return int(config_get(config, "defaults.max_agents_per_client", 4))
    except (TypeError, ValueError):
        return 4


def agent_stale_seconds(config):
    try:
        return int(config_get(config, "defaults.agent_stale_seconds", 900))
    except (TypeError, ValueError):
        return 900


def agent_is_stale(agent_doc, config, now=None):
    try:
        age = ((now or now_utc())
               - parse_ts(agent_doc.get("last_seen"))).total_seconds()
    except (ValueError, TypeError):
        return True
    return age > agent_stale_seconds(config)


# --------------------------------------------------------------------------- #
# v1.3 first-in-last-out (先入后出)
# --------------------------------------------------------------------------- #
# A real run failed because the project's first entrant (PROJECT.json
# ``created_by``, which is immutable) ended its session while other clients were
# still working. ``owner`` is NOT used for this: it can be reassigned, while the
# first entrant is a historical fact. ``session-guard`` uses these helpers to
# keep the first entrant alive until every other active agent has left.

def first_entrant(project):
    """v1.3: the project's first entrant (immutable ``created_by``) or None."""
    if not isinstance(project, dict):
        return None
    return project.get("created_by") or None


def is_first_entrant(project, agent_id):
    """v1.3: True when ``agent_id`` is the project's first entrant."""
    owner = first_entrant(project)
    return bool(owner and agent_id and owner == agent_id)


def active_peers(pdir, agent_id, config, now=None):
    """v1.3: other agents that are ``active`` and not stale.

    Returns ``[{agent_id, client, role, last_seen}]`` sorted by agent_id; the
    calling agent is always excluded. "Active" means registry ``status ==
    ``active`` and ``last_seen`` within ``defaults.agent_stale_seconds`` (the
    same rule as :func:`agent_is_stale`), so a client that stopped heartbeating
    stops blocking the first entrant.
    """
    now = now or now_utc()
    peers = []
    for doc in all_agents(pdir):
        peer_id = doc.get("agent_id")
        if not peer_id or peer_id == agent_id:
            continue
        if doc.get("status") != "active":
            continue
        if agent_is_stale(doc, config, now):
            continue
        peers.append({
            "agent_id": peer_id,
            "client": doc.get("client"),
            "role": agent_role(doc),
            "last_seen": doc.get("last_seen"),
        })
    peers.sort(key=lambda item: item["agent_id"] or "")
    return peers


def client_agent_stats(pdir, client, config):
    """A18.2: per-client capacity accounting (stale agents free a slot)."""
    client = normalize_client(client)
    agents = [doc for doc in all_agents(pdir)
              if same_client(doc.get("client"), client)]
    now = now_utc()
    active = [doc for doc in agents if not agent_is_stale(doc, config, now)]
    capacity = max_agents_per_client(config, client)
    return {
        "client": client,
        "capacity": capacity,
        "agents": len(agents),
        "active": len(active),
        "slots_free": max(0, capacity - len(active)),
    }


def check_client_capacity(pdir, client, config):
    """A18.2: raise exit 5 when a NEW agent would exceed client capacity."""
    stats = client_agent_stats(pdir, client, config)
    if stats["active"] >= stats["capacity"]:
        raise SwarmError(
            "CLIENT_CAPACITY_EXCEEDED",
            "client %s already has %d active agent(s); capacity is %d"
            % (stats["client"], stats["active"], stats["capacity"]),
            EXIT_POLICY,
            {"client": stats["client"], "capacity": stats["capacity"],
             "active_agents": stats["active"]})
    return stats


def ensure_agent(pdir, project_id, agent_id, client, capabilities=None,
                 name=None, session_id="", max_concurrency=None,
                 config=None, role=None, parent_agent=None, client_slot=None):
    """Upsert the project agent registry entry. Returns ``(doc, created)``.

    A18: new registrations honour ``defaults.max_agents_per_client`` (exit 5
    ``CLIENT_CAPACITY_EXCEEDED``); existing agents/heartbeats are always
    allowed. ``role``/``parent_agent``/``client_slot`` live in
    ``metadata`` and are only overwritten when explicitly provided.
    """
    client = normalize_client(client)
    config = config or DEFAULT_CONFIG
    _validate_agent_fields(agent_id, client, capabilities)
    existing = read_agent(pdir, agent_id)
    if existing is None:
        with lock(pdir, "project", timeout=lock_timeout_of(config),
                  stale_seconds=stale_lock_of(config)):
            existing = read_agent(pdir, agent_id)
            if existing is None:
                check_client_capacity(pdir, client, config)
                effective_role = role or "coordinator"
                slot = client_slot
                if slot is None and effective_role == "worker":
                    slot = derive_client_slot(agent_id)
                if max_concurrency is None:
                    max_concurrency = 1 if effective_role == "worker" else 2
                metadata = {"role": effective_role,
                            "parent_agent": parent_agent,
                            "client_slot": slot}
                doc = {
                    "agent_id": agent_id,
                    "name": name or agent_id,
                    "client": client,
                    "session_id": session_id or "",
                    "capabilities": list(capabilities or []),
                    "status": "active",
                    "max_concurrency": int(max_concurrency),
                    "current_tasks": [],
                    "joined_at": ts_str(),
                    "last_seen": ts_str(),
                    "metadata": metadata,
                    "version": 1,
                }
                try:
                    create_json_exclusive(agent_path(pdir, agent_id), doc)
                    return doc, True
                except FileExistsError:
                    existing = read_agent(pdir, agent_id)
    if capabilities is not None:
        merged_caps = sorted(set(existing.get("capabilities") or [])
                             | set(capabilities))
    else:
        merged_caps = list(existing.get("capabilities") or [])

    def patch(doc):
        doc["capabilities"] = merged_caps
        if name:
            doc["name"] = name
        if session_id:
            doc["session_id"] = session_id
        if max_concurrency:
            doc["max_concurrency"] = int(max_concurrency)
        metadata = dict(doc.get("metadata") or {})
        if role:
            metadata["role"] = role
        if "role" not in metadata:
            metadata["role"] = "coordinator"
        if parent_agent is not None:
            metadata["parent_agent"] = parent_agent
        if client_slot is not None:
            metadata["client_slot"] = client_slot
        doc["metadata"] = metadata
        doc["status"] = "active"

    return update_agent(pdir, agent_id, patch), False


def update_agent(pdir, agent_id, patch_fn, retries=6):
    """CAS-patch an agent doc; ``patch_fn(doc)`` mutates a copy in place."""
    path = agent_path(pdir, agent_id)
    last_error = None
    for _ in range(retries):
        current = read_json(path)
        new_doc = copy.deepcopy(current)
        patch_fn(new_doc)
        new_doc["last_seen"] = ts_str()
        try:
            return write_json_versioned(path, new_doc, current.get("version"))
        except SwarmError as exc:
            if exc.code != "VERSION_CONFLICT":
                raise
            last_error = exc
            time.sleep(0.01)
    raise last_error or SwarmError("VERSION_CONFLICT",
                                   "agent update failed for %s" % agent_id,
                                   EXIT_CONFLICT)


def update_agent_tasks(pdir, agent_id, add=None, remove=None):
    if read_agent(pdir, agent_id) is None:
        return None

    def patch(doc):
        current = list(doc.get("current_tasks") or [])
        if add and add not in current:
            current.append(add)
        if remove:
            current = [item for item in current if item != remove]
        doc["current_tasks"] = current

    return update_agent(pdir, agent_id, patch)


def live_claims_of(pdir, agent_id):
    """Live (non-expired) claims currently held by ``agent_id``.

    P1-13.8: a takeover/verify/completion retires a claim without the old
    holder being involved, so ``current_tasks`` can keep entries whose claim
    file is gone or was re-issued to someone else. Reconcile paths need the
    authoritative live set; the claim files are that authority.
    """
    held = []
    for path in sorted((board_dir(pdir) / "claims").glob("*.json")):
        try:
            claim = read_json(path)
        except (OSError, ValueError):
            continue
        if not isinstance(claim, dict):
            continue
        if claim.get("agent_id") != agent_id:
            continue
        if claim_is_expired(claim):
            continue
        held.append(claim)
    return held


def reconcile_agent_tasks(pdir, agent_id):
    """Drop ``current_tasks`` entries that no longer have a live claim.

    Best-effort, idempotent self-heal: every entry whose claim file is
    missing, expired, or held by another agent is removed. Returns the list of
    removed task ids (empty when nothing needed healing). Callers may run it
    on heartbeat and before the concurrency check so a stale entry can never
    deadlock an agent at its ``max_concurrency`` (P1-13.8 incident:
    ``takeover`` left T-002/T-004 in the old holder's ``current_tasks``
    forever; with ``max_concurrency == 2`` the agent could claim nothing).
    """
    doc = read_agent(pdir, agent_id)
    if doc is None:
        return []
    current = list(doc.get("current_tasks") or [])
    if not current:
        return []
    live_ids = {claim.get("task_id") for claim in live_claims_of(pdir, agent_id)}
    stale = [task_id for task_id in current if task_id not in live_ids]
    if not stale:
        return []

    def patch(agent_doc):
        remaining = [item for item in (agent_doc.get("current_tasks") or [])
                     if item in live_ids]
        agent_doc["current_tasks"] = remaining

    update_agent(pdir, agent_id, patch)
    return stale


def renew_live_claim(pdir, project_id, agent, client, session_id, task_id,
                     lease_seconds, config, token=None, auto=False):
    """v1.13.8 core renew path: extend a live lease held by ``agent``.

    Shared by manual ``claim_task.py renew`` and the liveness-driven
    auto-renew. Takes the task lock, CAS-writes the claim file, syncs the
    embedded ``task.claim`` and emits ``task.renewed``. Raises SwarmError
    (LEASE_LOST / LEASE_EXPIRED / CLAIM_TAKEN) when the claim is gone, held
    by someone else, or already expired.
    """
    with lock(pdir, "task-{}".format(task_id),
              timeout=lock_timeout_of(config),
              stale_seconds=stale_lock_of(config)):
        claim = read_json(claim_path(pdir, task_id)) \
            if claim_path(pdir, task_id).is_file() else None
        if claim is None:
            raise SwarmError("LEASE_LOST", "%s has no live claim" % task_id,
                             EXIT_CONFLICT, {"task_id": task_id})
        if token and claim.get("fencing_token") != token:
            raise SwarmError(
                "LEASE_LOST",
                "fencing token mismatch for %s (presented %r, live %r)"
                % (task_id, token, claim.get("fencing_token")),
                EXIT_CONFLICT,
                {"task_id": task_id, "presented": token,
                 "live": claim.get("fencing_token")})
        if claim.get("agent_id") != agent:
            raise SwarmError(
                "LEASE_LOST",
                "%s is held by %s, not %s"
                % (task_id, claim.get("agent_id"), agent),
                EXIT_CONFLICT,
                {"task_id": task_id, "holder": claim.get("agent_id"),
                 "actor": agent})
        if claim_is_expired(claim):
            raise SwarmError(
                "LEASE_EXPIRED",
                "the claim on %s expired at %s; take it over with "
                "claim_task.py takeover --task %s --reason ..."
                % (task_id, claim.get("lease_until"), task_id),
                EXIT_CONFLICT,
                {"task_id": task_id, "lease_until": claim.get("lease_until")})
        now = ts_str()
        updated_claim = copy.deepcopy(claim)
        updated_claim["renewed_at"] = now
        updated_claim["lease_until"] = ts_add(now, lease_seconds)
        written_claim = write_json_versioned(
            claim_path(pdir, task_id), updated_claim, claim.get("version"))
        current = read_task(pdir, task_id)
        for _ in range(6):
            if not isinstance(current.get("claim"), dict):
                raise SwarmError(
                    "LEASE_LOST", "%s no longer carries a claim" % task_id,
                    EXIT_CONFLICT, {"task_id": task_id})
            if current["claim"].get("fencing_token") != claim["fencing_token"]:
                raise SwarmError(
                    "LEASE_LOST", "%s was taken over by someone else" % task_id,
                    EXIT_CONFLICT, {"task_id": task_id})
            merged = copy.deepcopy(current)
            merged["claim"]["lease_until"] = written_claim["lease_until"]
            try:
                write_json_versioned(task_path(pdir, task_id), merged,
                                     current.get("version"))
                break
            except SwarmError as exc:
                if exc.code != "VERSION_CONFLICT":
                    raise
                current = read_task(pdir, task_id)
    emit_event(pdir, project_id, agent, client, session_id, "task.renewed",
               "renewed %s until %s" % (task_id, written_claim["lease_until"]),
               task_id=task_id,
               details={"lease_until": written_claim["lease_until"],
                        "fencing_token": claim["fencing_token"],
                        "auto": auto},
               config=config)
    return written_claim


def auto_renew_claims(pdir, project, agent, client, session_id, config):
    """v1.13.8 lease-follows-liveness: renew this agent's live claims that are
    within ``defaults.claim_renew_seconds`` (default 300s) of expiry.

    The P1-13.8 incident: a heads-down agent renewed at 14:11, claimed another
    task at 14:28 (refreshing liveness but not the first lease), the first
    lease expired at 14:41 and a coordinator took the task over at 14:44 —
    duplicated work, and the takeover left stale ``current_tasks`` behind.
    Hooking renewal onto every agent touch (ensure_agent/heartbeat) means any
    observable liveness also keeps the leases alive; a genuinely dead agent
    stops touching the board, its lease still expires, takeover still works.

    Only *live* claims are extended — an expired claim is a takeover decision,
    never a silent renewal. Returns ``(renewed, lost)`` task-id lists.
    """
    try:
        ensure_project_writable(project, pdir, "renew")
    except SwarmError:
        return [], []
    window = int(config_get(config, "defaults.claim_renew_seconds", 300))
    renewed, lost = [], []
    for claim in live_claims_of(pdir, agent):
        task_id = claim.get("task_id")
        try:
            remaining = (parse_ts(claim.get("lease_until"))
                         - now_utc()).total_seconds()
            span = (parse_ts(claim.get("lease_until"))
                    - parse_ts(claim.get("renewed_at"))).total_seconds()
        except ValueError:
            continue
        # Trigger when half the negotiated span has decayed (capped at the
        # renew window): an agent touching the board twice per lease period
        # keeps its claims alive, a fresh claim is never re-written on the
        # spot, and an explicit short --lease/--renew is respected (its span
        # is small, so the trigger fires only near its own end).
        if remaining >= max(min(window, span / 2.0), 1.0):
            continue
        # Renew to at least two windows so the post-renew lease sits a full
        # window above any trigger — otherwise a span <= window would
        # re-trigger on every command and spam task.renewed events.
        lease = max(int(span), 2 * window) or int(
            config_get(config, "defaults.lease_seconds", 1800))
        try:
            renew_live_claim(pdir, project.get("project_id"), agent, client,
                             session_id, task_id, lease, config, auto=True)
            renewed.append(task_id)
        except SwarmError:
            lost.append(task_id)
    return renewed, lost


def _liveness_auto_renew(pdir, project_id, agent_id, client, session_id,
                         config):
    """v1.13.8 hook: keep this agent's live leases alive while it touches the
    board. Best-effort by design — it must never break the host command.
    """
    try:
        claims_dir = board_dir(pdir) / "claims"
        if not claims_dir.is_dir():
            return [], []
        project = read_json(project_json_path(pdir))
        if not isinstance(project, dict) or not project.get("project_id"):
            return [], []
        return auto_renew_claims(pdir, project, agent_id, client, session_id,
                                 config)
    except Exception:
        return [], []


def claim_ref(claim):
    """The 7-field claim object embedded in ``task.claim``."""
    return {
        "agent_id": claim.get("agent_id"),
        "client": claim.get("client"),
        "session_id": claim.get("session_id", ""),
        "claimed_at": claim.get("claimed_at"),
        "lease_until": claim.get("lease_until"),
        "fencing_token": claim.get("fencing_token"),
        "claim_seq": claim.get("claim_seq"),
    }


def claim_is_expired(claim, now=None):
    now = now or now_utc()
    try:
        return parse_ts(claim.get("lease_until")) <= now
    except ValueError:
        return True


def archive_claim(pdir, claim, status):
    """Write a terminal record into claims/history and return it."""
    record = copy.deepcopy(claim)
    record["status"] = status
    write_json(claim_history_path(pdir, record["task_id"], record["claim_seq"]),
               record)
    return record


def task_deps_satisfied(pdir, task, tasks_by_id=None):
    """Return ``(ok, problems)``; problems carry CONTRACT codes."""
    deps = task.get("dependencies") or []
    if not deps:
        return True, []
    cache = tasks_by_id
    problems = []
    for dep in deps:
        if cache is not None:
            other = cache.get(dep)
        else:
            path = task_path(pdir, dep)
            other = read_json(path) if path.is_file() else None
        if other is None:
            problems.append({"code": "DEP_UNSATISFIED", "task_id": dep,
                             "detail": "missing"})
            continue
        status = other.get("status")
        if status == "completed":
            continue
        if status in ("cancelled", "superseded"):
            problems.append({"code": "DEP_FAILED", "task_id": dep,
                             "detail": status})
        else:
            problems.append({"code": "DEP_UNSATISFIED", "task_id": dep,
                             "detail": status})
    return not problems, problems


def promote_ready_tasks(pdir, project, agent_id, client=None, session_id=None,
                        config=None, dry_run=False):
    """Auto-promote ``proposed`` tasks whose dependencies are all completed.

    Why this exists: ``CLAIMABLE_TASK_STATUSES`` only admits ``ready`` and
    ``needs_approval``, while ``validate_task create`` derives ``proposed``
    unless the creator passes ``--ready`` *and* every dependency is already
    completed. Nothing used to promote ``proposed`` afterwards, so a planner
    that authored a task graph up-front left every downstream task stuck in
    ``proposed`` forever — the claim market looked empty and every agent but
    the single one holding the frontier task sat idle (observed: 11 agents
    online, ``current_tasks=[]``, one ``in_progress``, seven ``proposed``).

    Rules (deliberately conservative):
      * only ``proposed`` -> ``ready``; no other transition is automated;
      * every dependency must be ``completed`` (``task_deps_satisfied``);
      * ``risk_level == 'high'`` is **never** auto-promoted — it must keep
        going through the human approval gate in ``validate_task transition``;
      * CAS write per task under the per-task lock (same as transition), so a
        concurrent claim/transition makes this a no-op instead of a rollback;
      * emits ``task.updated`` (no new event type) with reason
        ``auto-promote: dependencies satisfied``.

    Returns ``{"promoted": [...], "skipped": [...], "bottlenecks": [...]}``.
    """
    tasks_by_id = {task.get("task_id"): task for task in all_tasks(pdir)
                   if task.get("task_id")}
    promoted = []
    skipped = []
    for task_id in sorted(tasks_by_id):
        task = tasks_by_id[task_id]
        if task.get("status") != "proposed":
            continue
        deps = task.get("dependencies") or []
        if not deps:
            # No dependencies at all: a plain proposed task is claimable as
            # soon as the planner says so, but silently promoting every
            # dependency-free task would bypass the planner's intent. Only
            # dependency-gated tasks are handled here.
            skipped.append({"task_id": task_id, "reason": "no_dependencies"})
            continue
        if task.get("risk_level") == "high":
            skipped.append({"task_id": task_id, "reason": "high_risk_needs_approval"})
            continue
        ok, problems = task_deps_satisfied(pdir, task, tasks_by_id)
        if not ok:
            skipped.append({"task_id": task_id, "reason": "deps_unsatisfied",
                            "problems": problems})
            continue
        promoted.append(task_id)
        if dry_run:
            continue
        with lock(pdir, "task-%s" % task_id,
                  timeout=lock_timeout_of(config),
                  stale_seconds=stale_lock_of(config)):
            current = read_task(pdir, task_id)
            # Re-check under the lock: a concurrent claim/transition wins.
            if current.get("status") != "proposed":
                promoted.pop()
                skipped.append({"task_id": task_id, "reason": "changed_under_lock"})
                continue
            merged = copy.deepcopy(current)
            merged["status"] = "ready"
            write_json_versioned(task_path(pdir, task_id), merged,
                                 current.get("version"))
        emit_event(pdir, project.get("project_id"), agent_id, client, session_id,
                   "task.updated",
                   "%s proposed -> ready (auto-promote: dependencies satisfied)"
                   % task_id,
                   task_id=task_id,
                   details={"from": "proposed", "to": "ready",
                            "reason": "auto-promote: dependencies satisfied",
                            "dependencies": deps},
                   config=config)
    return {"promoted": promoted, "skipped": skipped,
            "bottlenecks": dependency_bottlenecks(tasks_by_id)}


def dependency_bottlenecks(tasks_by_id, min_blocked=2):
    """Report tasks that gate the most unfinished work (parallelism killers).

    A planner that chains every downstream task behind one prerequisite turns
    a wide graph into a single-file queue: the board can only ever expose one
    claimable task, so no amount of agents/contexts can run in parallel. This
    surfaces that shape so the controller can nudge the planner to unchain the
    tasks that do not really depend on the gate.
    """
    blocked_by = {}
    for task in tasks_by_id.values():
        if task.get("status") in ("completed", "cancelled", "superseded",
                                  "failed", "dropped"):
            continue
        for dep in (task.get("dependencies") or []):
            record = blocked_by.setdefault(dep, [])
            record.append(task.get("task_id"))
    rows = []
    for dep, waiting in blocked_by.items():
        if len(waiting) < min_blocked:
            continue
        gate = tasks_by_id.get(dep) or {}
        rows.append({"task_id": dep, "status": gate.get("status"),
                     "blocks": len(waiting), "blocked_tasks": sorted(waiting)})
    rows.sort(key=lambda row: (-row["blocks"], row["task_id"]))
    return rows


def find_dependency_cycles(deps_by_id):
    """Return dependency cycles as lists of task ids (each cycle appears once)."""
    cycles = []
    seen = set()
    visiting = []
    visited = set()

    def visit(node):
        if node in visited:
            return
        if node in visiting:
            start = visiting.index(node)
            cycle = visiting[start:] + [node]
            key = tuple(sorted(cycle))
            if key not in seen:
                seen.add(key)
                cycles.append(cycle)
            return
        visiting.append(node)
        for dep in deps_by_id.get(node, []):
            if dep in deps_by_id:
                visit(dep)
        visiting.pop()
        visited.add(node)

    for node in sorted(deps_by_id):
        visit(node)
    return cycles


def read_profile_tasks(tasks):
    return {task.get("task_id"): task for task in tasks if task.get("task_id")}


def resolve_artifact_path(pdir, rel_path):
    """Resolve a project-relative artifact path; reject absolute / escaping."""
    raw = str(rel_path or "")
    if not raw:
        raise SwarmError("SEMANTIC_INVALID", "artifact path is empty",
                         EXIT_USAGE, {"path": raw})
    normalized = raw.replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        raise SwarmError("SEMANTIC_INVALID",
                         "artifact path must be relative: %r" % raw,
                         EXIT_USAGE, {"path": raw})
    parts = normalized.split("/")
    if ".." in parts:
        raise SwarmError("SEMANTIC_INVALID",
                         "artifact path must stay inside the project: %r" % raw,
                         EXIT_USAGE, {"path": raw})
    base = pathlib.Path(pdir)
    target = pathlib.Path(os.path.abspath(os.path.join(str(base), normalized)))
    base_key = _path_key(base)
    target_key = _path_key(target)
    if target_key != base_key and not target_key.startswith(base_key + os.sep):
        raise SwarmError("SEMANTIC_INVALID",
                         "artifact path escapes the project: %r" % raw,
                         EXIT_USAGE, {"path": raw})
    return target


# --------------------------------------------------------------------------- #
# 策略 C：不可变证据快照（content-addressed evidence blob）
# --------------------------------------------------------------------------- #
# 多 agent 并行写同一工作目录会产生竞争版本（同一 path 先后被写成不同内容）。
# 交付只记「活路径 + 哈希」时，submit 与 verify 之间文件被改 → 哈希必炸（TOCTOU），
# 验收者还得做时间戳取证分辨哪个是权威版——这是非目标开销。
# 解决：submit 时把产物字节冻结成内容寻址的不可变 blob，交付记录 blob 路径，
# verify 对 blob 校验。**非破坏性**：活文件原样保留，不删任何并行写入。

def artifact_blob_path(pdir, sha256):
    """Content-addressed immutable evidence blob path for an artifact sha256."""
    return pathlib.Path(pdir) / "artifacts" / ".blobs" / str(sha256)


def snapshot_artifact_blob(pdir, src, sha256):
    """Freeze an artifact's bytes into an immutable content-addressed blob.

    Idempotent (same sha256 == same content → reuse); non-destructive (the live
    file is untouched). Atomic temp+rename; re-hashes the copy before finalizing.
    Returns the blob path. Raises EVIDENCE_INVALID if the copy mismatches.
    """
    blob = artifact_blob_path(pdir, sha256)
    if blob.is_file():
        return blob
    blob.parent.mkdir(parents=True, exist_ok=True)
    tmp = blob.with_name(blob.name + ".%d.tmp" % os.getpid())
    try:
        shutil.copyfile(str(src), str(tmp))
        if sha256_file(tmp) != sha256:
            raise SwarmError("EVIDENCE_INVALID",
                             "artifact snapshot hash mismatch: %r" % str(src),
                             EXIT_USAGE, {"path": str(src), "sha256": sha256})
        os.replace(str(tmp), str(blob))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return blob


def artifact_evidence_path(pdir, entry):
    """Path to read for hash/bytes verification.

    Prefer the immutable blob frozen at submit (entry['blob'], or by sha256);
    fall back to the live project-relative path for legacy deliveries without a
    blob. This makes verification immune to post-submit parallel writes.
    """
    rel_blob = entry.get("blob")
    if rel_blob:
        try:
            resolved = resolve_artifact_path(pdir, rel_blob)
            if resolved.is_file():
                return resolved
        except SwarmError:
            pass
    sha = entry.get("sha256")
    if sha:
        blob = artifact_blob_path(pdir, sha)
        if blob.is_file():
            return blob
    return resolve_artifact_path(pdir, entry.get("path"))


# --------------------------------------------------------------------------- #
# v1.4 human approval gate (single-point, idempotent, mergeable, auditable)
# --------------------------------------------------------------------------- #
# A real run had T-007 and T-008 both in needs_approval and three clients each
# asked the user "approve publishing?" on their own. needs_approval carried no
# requester/lease/idempotency semantics, so every client could open its own user
# conversation. The helpers below make the *question* a shared project resource:
# one unexpired ``asked`` record per project, several tasks merged into one
# record, and the answer recorded once (CAS) instead of being guessed.

def _load_approval_docs(pdir):
    """Tolerant approval loader: a broken record must not break read-only guards."""
    directory = approvals_dir(pdir)
    if not directory.is_dir():
        return []
    docs = []
    for path in sorted(directory.glob("*.json")):
        if not path.is_file():
            continue
        try:
            doc = read_json(path)
        except SwarmError:
            continue
        if isinstance(doc, dict):
            docs.append(doc)
    return docs


def all_approvals(pdir):
    """Every approval request under ``approvals/`` (sorted by file name)."""
    return _load_approval_docs(pdir)


def read_approval(pdir, task_id):
    """The approval request file named after *task_id* (``None`` when absent)."""
    path = approval_path(pdir, task_id)
    if not path.is_file():
        return None
    return read_json(path)


def approval_is_expired(doc, now=None):
    """True when a record can no longer be used to wait for/answer the user.

    ``expired`` is terminal; an ``asked`` record is expired once ``expires_at``
    is reached (``<= now``, so ``--ttl 0`` is immediately expired). Unparseable
    timestamps count as expired (conservative: never block the project forever).
    """
    if not isinstance(doc, dict):
        return True
    status = doc.get("status")
    if status == "expired":
        return True
    if status != "asked":
        return False
    now = now or now_utc()
    try:
        return parse_ts(doc.get("expires_at")) <= now
    except (TypeError, ValueError):
        return True


def is_approval_active(doc, now=None):
    """True when *doc* is the currently waiting-for-user question."""
    return (isinstance(doc, dict) and doc.get("status") == "asked"
            and not approval_is_expired(doc, now))


def word_count(text):
    """dsh-superagent-style mixed-script word count.

    Each CJK character counts as one word; every other run of word characters
    counts as one token. Punctuation and whitespace do not count. This is the
    unit behind :data:`APPROVAL_MAX_WORDS`.
    """
    words = 0
    in_token = False
    for ch in str(text or ""):
        if ("\u4e00" <= ch <= "\u9fff" or "\u3400" <= ch <= "\u4dbf"
                or "\u3040" <= ch <= "\u30ff" or "\uac00" <= ch <= "\ud7af"
                or "\uf900" <= ch <= "\ufaff"):
            words += 1
            in_token = False
        elif ch.isalnum():
            if not in_token:
                words += 1
                in_token = True
        else:
            in_token = False
    return words


def approval_summary_problems(summary):
    """Validate a user-facing approval question (v1.10 discipline).

    Returns a list of problem strings (empty = valid): the summary must be a
    single answerable question and fit within :data:`APPROVAL_MAX_WORDS` words.
    A question is recognized by an explicit question mark or a common
    question-form hint; anything else reads as a statement/report, which is
    exactly what this gate rejects.
    """
    text = str(summary or "").strip()
    problems = []
    if not text:
        problems.append("summary is empty")
        return problems
    looks_like_question = any(mark in text for mark in APPROVAL_QUESTION_MARKS) \
        or any(hint in text.lower() for hint in APPROVAL_QUESTION_HINTS)
    if not looks_like_question:
        problems.append(
            "summary must be one answerable question (end it with ?/？ or use "
            "是否/能否/approve? phrasing), not a report or statement")
    marks = sum(text.count(mark) for mark in APPROVAL_QUESTION_MARKS)
    if marks > 1:
        problems.append(
            "ask one question at a time (found %d question marks); split the "
            "rest into a later ask" % marks)
    words = word_count(text)
    if words > APPROVAL_MAX_WORDS:
        problems.append(
            "summary is %d words; keep user-facing questions within %d words "
            "(CJK chars count one word each)" % (words, APPROVAL_MAX_WORDS))
    return problems


def active_approval(pdir, now=None):
    """The project's single unexpired ``asked`` approval (or ``None``)."""
    docs = [doc for doc in _load_approval_docs(pdir)
            if is_approval_active(doc, now)]
    if not docs:
        return None
    docs.sort(key=lambda doc: (doc.get("asked_at") or "",
                               doc.get("approval_id") or ""))
    return docs[0]


def approval_for_task(pdir, task_id):
    """The record whose ``tasks`` cover *task_id* (active first, then the file)."""
    candidates = [doc for doc in _load_approval_docs(pdir)
                  if task_id in (doc.get("tasks") or [])]
    for doc in candidates:
        if is_approval_active(doc):
            return doc
    direct = read_approval(pdir, task_id)
    if direct is not None:
        return direct
    return candidates[0] if candidates else None


def expire_approvals(pdir, now=None):
    """Lazily persist ``asked`` -> ``expired``; returns the expired main task ids.

    The caller MUST hold the project lock. Expiry is materialised on disk so the
    project's single-question slot is released for an audit-visible reason and
    an expired record can never be mistaken for a pending question.
    """
    now = now or now_utc()
    expired = []
    directory = approvals_dir(pdir)
    if not directory.is_dir():
        return expired
    for path in sorted(directory.glob("*.json")):
        if not path.is_file():
            continue
        try:
            doc = read_json(path)
        except SwarmError:
            continue
        if not isinstance(doc, dict) or doc.get("status") != "asked":
            continue
        if not approval_is_expired(doc, now):
            continue
        updated = copy.deepcopy(doc)
        updated["status"] = "expired"
        try:
            write_json_versioned(path, updated, doc.get("version"))
        except SwarmError as exc:
            if exc.code != "VERSION_CONFLICT":
                raise
            continue
        expired.append(path.stem)
    return expired


def pending_approval_tasks(pdir, now=None):
    """One row per ``needs_approval`` task, annotated with the active question.

    Rows are ``{task_id, status, approval_id, covered, requester_agent,
    expires_at}``; ``covered`` is true when the project's active approval covers
    that task (so asking again would be a duplicate question).
    """
    active = active_approval(pdir, now)
    covered = set(active.get("tasks") or []) if active else set()
    now = now or now_utc()
    rows = []
    for task in all_tasks(pdir):
        if task.get("status") != "needs_approval":
            continue
        task_id = task.get("task_id")
        is_covered = task_id in covered
        claim_file = claim_path(pdir, task_id)
        claim = read_json(claim_file) if claim_file.is_file() else None
        claim_live = bool(claim and not claim_is_expired(claim, now))
        rows.append({
            "task_id": task_id,
            "status": "needs_approval",
            "approval_id": active.get("approval_id") if is_covered else None,
            "covered": bool(is_covered),
            "requester_agent": (active.get("requester_agent")
                                if is_covered else None),
            "expires_at": active.get("expires_at") if is_covered else None,
            "claimed_by": claim.get("agent_id") if claim_live else None,
            "claim_live": claim_live,
            "claim_expired_holder": (claim.get("agent_id")
                                     if claim and not claim_live else None),
        })
    rows.sort(key=lambda row: row.get("task_id") or "")
    return rows


def approval_state(pdir, now=None):
    """Read-only ``{active, pending}`` snapshot used by enter/status/session-guard."""
    return {"active": active_approval(pdir, now),
            "pending": pending_approval_tasks(pdir, now)}


# --------------------------------------------------------------------------- #
# Archived projects and single-planner lease (CONTRACT A17.3/A17.4)
# --------------------------------------------------------------------------- #

def plan_lease_path(pdir):
    return board_dir(pdir) / "plan.lease.json"


def archive_reason(pdir):
    """Reason recorded by the project.updated event that archived the project."""
    for event in reversed(list(iter_events(pdir))):
        if event.get("type") != "project.updated":
            continue
        details = event.get("details") or {}
        changes = details.get("changes") or {}
        if (changes.get("status") or {}).get("to") == "archived":
            return details.get("reason") or ""
    return ""


def ensure_project_active(project, pdir=None):
    """A17.4: refuse mutating work on an archived project (exit 4)."""
    if project.get("status") != "archived":
        return project
    reason = archive_reason(pdir) if pdir is not None else ""
    message = "project %s is archived" % project.get("project_id")
    if reason:
        message += " (%s)" % reason
    raise SwarmError("PROJECT_ARCHIVED", message, EXIT_NOT_FOUND,
                     {"project_id": project.get("project_id"),
                      "status": "archived", "reason": reason})


# --------------------------------------------------------------------------- #
# Project completion gate and liveness (v1.2)
#
# Real runs exposed agents ending a session while work was still open, and
# projects staying "completed" while new tasks were created afterwards. The
# completion gate below is the single source of truth for "is this project
# actually finished?"; ``ensure_project_writable`` is the read/write boundary.
# --------------------------------------------------------------------------- #

COMPLETION_ALLOWED_ACTIONS = [
    "release",
    "handoff",
    "status",
    "update --status active（重开）",
]


def open_tasks(pdir):
    """Tasks whose status is not terminal (completed/cancelled/superseded)."""
    return [task for task in all_tasks(pdir)
            if task.get("status") not in TERMINAL_TASK_STATUSES]


def completion_blockers(project, pdir):
    """v1.2: structured reasons ``project --status completed`` must be refused.

    Returns ``{"ready", "blockers", "categories", "counts"}`` where ``blockers``
    is a flat list (each entry carries ``kind``) and ``categories`` groups the
    same rows under ``open_tasks`` / ``live_claims`` / ``pending_deliveries``.
    """
    del project  # kept for symmetry with ensure_project_writable / future policy
    pdir = pathlib.Path(pdir)
    now = now_utc()
    tasks = all_tasks(pdir)
    tasks_by_id = {task.get("task_id"): task for task in tasks}
    open_rows = []
    for task in tasks:
        status = task.get("status")
        if status in TERMINAL_TASK_STATUSES:
            continue
        open_rows.append({"task_id": task.get("task_id"), "status": status,
                          "title": task.get("title")})
    open_rows.sort(key=lambda item: item.get("task_id") or "")
    claim_rows = []
    orphaned = []
    for claim in live_claims(pdir):
        task = tasks_by_id.get(claim.get("task_id"))
        if task is None or task.get("status") in TERMINAL_TASK_STATUSES:
            continue
        if not claim_is_expired(claim, now):
            claim_rows.append({"task_id": claim.get("task_id"),
                               "agent_id": claim.get("agent_id"),
                               "lease_until": claim.get("lease_until")})
        else:
            orphaned.append({"task_id": claim.get("task_id"),
                             "agent_id": claim.get("agent_id"),
                             "lease_until": claim.get("lease_until")})
    claim_rows.sort(key=lambda item: item.get("task_id") or "")
    orphaned.sort(key=lambda item: item.get("task_id") or "")
    delivery_rows = []
    for delivery in all_deliveries(pdir):
        if delivery.get("status") != "submitted":
            continue
        delivery_rows.append({"delivery_id": delivery.get("delivery_id"),
                              "task_id": delivery.get("task_id")})
    delivery_rows.sort(key=lambda item: item.get("delivery_id") or "")
    blockers = ([dict(row, kind="open_task") for row in open_rows]
                + [dict(row, kind="live_claim") for row in claim_rows]
                + [dict(row, kind="pending_delivery")
                   for row in delivery_rows])
    categories = {
        "open_tasks": open_rows,
        "live_claims": claim_rows,
        "pending_deliveries": delivery_rows,
        "orphaned_claims": orphaned,
    }
    counts = {
        "open_tasks": len(open_rows),
        "live_claims": len(claim_rows),
        "pending_deliveries": len(delivery_rows),
        "orphaned_claims": len(orphaned),
    }
    return {"ready": not blockers, "blockers": blockers,
            "categories": categories, "counts": counts}


def ensure_project_writable(project, pdir, action):
    """v1.2: refuse mutating work on a completed project (exit 4).

    ``release`` / ``handoff`` / read-only commands keep working; a completed
    project must be reopened explicitly with ``update --status active``.
    Archived projects keep their existing PROJECT_ARCHIVED behaviour.
    """
    ensure_project_active(project, pdir)
    if (project or {}).get("status") != "completed":
        return project
    raise SwarmError(
        "PROJECT_COMPLETED",
        "project %s is completed; %s is not allowed (allowed: %s; reopen with "
        "discover_project.py update --status active --reason ...)"
        % (project.get("project_id"), action,
           ", ".join(COMPLETION_ALLOWED_ACTIONS)),
        EXIT_NOT_FOUND,
        {"project_id": project.get("project_id"), "status": "completed",
         "action": action, "allowed": list(COMPLETION_ALLOWED_ACTIONS)})


def orphaned_claims(pdir):
    """Expired claims whose task is still open (a client stopped mid-task)."""
    now = now_utc()
    tasks_by_id = {task.get("task_id"): task for task in all_tasks(pdir)}
    rows = []
    for claim in live_claims(pdir):
        task = tasks_by_id.get(claim.get("task_id"))
        if task is None or task.get("status") in TERMINAL_TASK_STATUSES:
            continue
        if not claim_is_expired(claim, now):
            continue
        rows.append({"task_id": claim.get("task_id"),
                     "agent_id": claim.get("agent_id"),
                     "lease_until": claim.get("lease_until")})
    rows.sort(key=lambda item: item.get("task_id") or "")
    return rows


def project_is_stalled(project, pdir, config, now=None, open_task_count=None):
    """v1.2: active project with open work and no fresh agent (none counts)."""
    if (project or {}).get("status") != "active":
        return False
    count = open_task_count
    if count is None:
        count = len(open_tasks(pdir))
    if count <= 0:
        return False
    now = now or now_utc()
    for doc in all_agents(pdir):
        if not agent_is_stale(doc, config, now):
            return False
    return True


def read_plan_lease(pdir):
    path = plan_lease_path(pdir)
    if not path.is_file():
        return None
    return read_json(path)


def plan_lease_seconds(config):
    try:
        return int(config_get(config, "defaults.plan_lease_seconds", 900))
    except (TypeError, ValueError):
        return 900


def is_plan_lease_valid(lease, now=None):
    if not isinstance(lease, dict):
        return False
    try:
        return parse_ts(lease.get("lease_until")) > (now or now_utc())
    except (ValueError, TypeError):
        return False


def _election_project_state(pdir):
    """Return (project, phase) for election-aware planning guards.

    Lazy import keeps swarmlib importable even if election.py is absent in an
    older distributed copy; legacy projects simply see ``(project, None)``.
    """
    try:
        import election as _election
    except Exception:  # pragma: no cover - old bundle / partial install
        return None, None
    try:
        project = read_json(project_json_path(pdir))
    except (OSError, ValueError, SwarmError):
        return None, None
    return project, _election.phase(project)


def acquire_plan_lease(pdir, project_id, agent_id, client, session_id, config):
    """Acquire or renew the single-planner lease (A17.3 + v1.12 election).

    Returns ``(lease_doc, owner_bool)``. O_EXCL creates, CAS renews; a valid
    lease held by another agent is returned with ``owner=False``.

    Election integration:
    - campaign/vote: nobody may acquire a planning lease (no planning yet);
    - integrating: only PROJECT.planner may own it, and the lease carries
      planner_round/planner_token so a stale round cannot be reused;
    - execution/legacy: previous behaviour.
    """
    project, election_phase = _election_project_state(pdir)
    if election_phase in ("campaign", "vote"):
        raise SwarmError(
            "ELECTION_IN_PROGRESS",
            "planning lease is unavailable during election phase %s; submit a "
            "platform / vote, then the elected planner acquires it"
            % election_phase,
            EXIT_CONFLICT, {"phase": election_phase})
    planner_agent = (project or {}).get("planner")
    planner_round = (project or {}).get("planner_round")
    planner_token = (project or {}).get("planner_token")
    if election_phase in ("sealed", "integrating"):
        if planner_agent != agent_id:
            raise SwarmError(
                "PLANNER_LEASE_MISMATCH",
                "only the elected planner %s may acquire the planning lease"
                % planner_agent,
                EXIT_CONFLICT,
                {"planner": planner_agent, "agent_id": agent_id,
                 "phase": election_phase})
        lease_election = {"planner_round": planner_round,
                          "election_token": planner_token}
    else:
        lease_election = {}

    seconds = plan_lease_seconds(config)
    timeout = lock_timeout_of(config)
    stale = stale_lock_of(config)
    with lock(pdir, "project", timeout=timeout, stale_seconds=stale):
        for _attempt in range(10):
            existing = read_plan_lease(pdir)
            now = now_utc()
            stamp = ts_str(now)
            expiry = ts_add(stamp, seconds)
            # A lease from an old election round cannot block the new planner.
            if existing is not None and election_phase in ("sealed", "integrating"):
                wrong_round = (existing.get("planner_round") not in (None, planner_round)
                               or existing.get("agent_id") != agent_id)
                if wrong_round:
                    try:
                        plan_lease_path(pdir).unlink()
                    except OSError:
                        pass
                    existing = None
            if existing is None:
                doc = {
                    "project_id": project_id,
                    "agent_id": agent_id,
                    "client": normalize_client(client),
                    "session_id": session_id or "",
                    "token": secrets.token_hex(4),
                    "created_at": stamp,
                    "lease_until": expiry,
                    "version": 1,
                }
                doc.update(lease_election)
                try:
                    create_json_exclusive(plan_lease_path(pdir), doc)
                    return doc, True
                except FileExistsError:
                    continue
            valid = is_plan_lease_valid(existing, now)
            if valid and existing.get("agent_id") != agent_id:
                return existing, False
            renewed = copy.deepcopy(existing)
            renewed["agent_id"] = agent_id
            renewed["client"] = normalize_client(client)
            renewed["session_id"] = session_id or ""
            renewed["lease_until"] = expiry
            renewed.update(lease_election)
            if not valid:
                renewed["token"] = secrets.token_hex(4)
                renewed["created_at"] = stamp
            expected = existing.get("version")
            renewed["version"] = int(expected or 0) + 1
            try:
                written = write_json_versioned(plan_lease_path(pdir), renewed,
                                               expected)
                return written, True
            except SwarmError as exc:
                if exc.code != "VERSION_CONFLICT":
                    raise
                continue
        raise SwarmError("VERSION_CONFLICT",
                         "could not acquire planning lease on %s" % project_id,
                         EXIT_CONFLICT, {"project_id": project_id})


def release_plan_lease(pdir, agent_id, config=None):
    """Delete the lease when it is held by ``agent_id`` (planning done)."""
    path = plan_lease_path(pdir)
    if not path.is_file():
        return False
    config = config or DEFAULT_CONFIG
    with lock(pdir, "project", timeout=lock_timeout_of(config),
              stale_seconds=stale_lock_of(config)):
        lease = read_plan_lease(pdir)
        if lease is not None and lease.get("agent_id") == agent_id:
            try:
                path.unlink()
            except OSError:
                pass
            return True
    return False


def check_planning_lease(pdir, agent_id):
    """A17.3 guard for creating the FIRST task of a project (v1.12 election)."""
    project, election_phase = _election_project_state(pdir)
    if election_phase in ("campaign", "vote"):
        raise SwarmError(
            "ELECTION_IN_PROGRESS",
            "the project is in election phase %s; tasks cannot be created "
            "until the elected planner finishes integration" % election_phase,
            EXIT_CONFLICT, {"phase": election_phase})
    if election_phase in ("sealed", "integrating"):
        planner = (project or {}).get("planner")
        if planner != agent_id:
            raise SwarmError(
                "PLANNER_LEASE_MISMATCH",
                "only the elected planner %s may create the first task" % planner,
                EXIT_CONFLICT,
                {"planner": planner, "agent_id": agent_id,
                 "phase": election_phase})
        lease = read_plan_lease(pdir)
        if lease is not None and is_plan_lease_valid(lease):
            if lease.get("agent_id") != agent_id:
                raise SwarmError(
                    "PLANNING_LEASE_HELD",
                    "project planning lease is held by %s until %s"
                    % (lease.get("agent_id"), lease.get("lease_until")),
                    EXIT_CONFLICT,
                    {"owner": lease.get("agent_id"),
                     "lease_until": lease.get("lease_until")})
            if (lease.get("planner_round") != (project or {}).get("planner_round")
                    or lease.get("election_token") != (project or {}).get("planner_token")):
                raise SwarmError(
                    "PLANNER_LEASE_MISMATCH",
                    "planning lease belongs to a stale election round/token",
                    EXIT_CONFLICT,
                    {"planner_round": (project or {}).get("planner_round"),
                     "lease_round": lease.get("planner_round")})
        return
    lease = read_plan_lease(pdir)
    if lease is None or not is_plan_lease_valid(lease):
        return
    if lease.get("agent_id") == agent_id:
        return
    raise SwarmError(
        "PLANNING_LEASE_HELD",
        "project planning lease is held by %s until %s; only the planner may "
        "create the first task" % (lease.get("agent_id"),
                                   lease.get("lease_until")),
        EXIT_CONFLICT,
        {"owner": lease.get("agent_id"),
         "lease_until": lease.get("lease_until")})


def invalidate_plan_lease(pdir, config=None):
    """Drop the lease on a new election round (old planner loses authority)."""
    config = config or DEFAULT_CONFIG
    with lock(pdir, "project", timeout=lock_timeout_of(config),
              stale_seconds=stale_lock_of(config)):
        path = plan_lease_path(pdir)
        if path.is_file():
            try:
                path.unlink()
                return True
            except OSError:
                return False
    return False


def planning_payload(lease, agent_id):
    if lease is None:
        return {"owner": False, "holder": None, "lease_until": None}
    return {
        "owner": lease.get("agent_id") == agent_id,
        "holder": lease.get("agent_id"),
        "lease_until": lease.get("lease_until"),
    }


# --------------------------------------------------------------------------- #
# Events
# --------------------------------------------------------------------------- #

def read_event_files(pdir):
    """Return ``[(path, lineno, text)]`` for every event line (append order)."""
    events_dir = pathlib.Path(pdir) / "board" / "events"
    if not events_dir.is_dir():
        return []
    records = []
    for path in sorted(events_dir.glob("*.jsonl")):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for lineno, line in enumerate(lines, 1):
            if line.strip():
                records.append((path, lineno, line))
    return records


def iter_events(pdir, since_date=None):
    """Yield parsed events oldest-first (skips malformed lines)."""
    for path, _lineno, text in read_event_files(pdir):
        if since_date and path.stem < since_date:
            continue
        try:
            doc = json.loads(text)
        except ValueError:
            continue
        if isinstance(doc, dict):
            yield doc


# --------------------------------------------------------------------------- #
# Event append index (review SW-6)
# --------------------------------------------------------------------------- #
# ``append_event`` used to materialize and parse *every* event file inside the
# ``events`` lock on each append (heartbeat dedupe + per-agent rate limit), i.e.
# O(E) per append -> O(E^2) over a busy project, and it kept the lock held while
# parsing (which fed SW-3). The process-local index below is built with one full
# scan on cold start and then kept current incrementally: files are fingerprinted
# by (size, mtime_ns), only a growing newest day file is read from its previous
# offset, and any other change (rewrite, truncation, deletion, a new file in the
# middle) falls back to a full rebuild. The JSONL files remain the single source
# of truth; the index is only a cache, so a stale or corrupt index can never
# change a heartbeat/rate decision, it only costs a rescan.
#
# Residual: the cache is per process. A fresh CLI process still pays one cold
# scan; long-lived emitters (``enter``/``follow`` loops, scripts that emit
# several events) amortize it. Persisting the cursor would be a follow-up.

_EVENT_INDEX = {}
_EVENT_INDEX_LOCK = threading.RLock()
_EVENT_INDEX_MAX_PROJECTS = 64


def _event_index_key(pdir):
    return os.path.normcase(os.path.abspath(str(pdir)))


def _event_file_states(events_dir):
    """``[(name, size, mtime_ns)]`` for ``*.jsonl``, oldest (by name) first."""
    states = []
    try:
        with os.scandir(str(events_dir)) as entries:
            for entry in entries:
                if not entry.name.endswith(".jsonl"):
                    continue
                try:
                    if not entry.is_file():
                        continue
                    stat = entry.stat()
                except OSError:
                    continue
                states.append((entry.name, stat.st_size, stat.st_mtime_ns))
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise SwarmError(
            "INTERNAL", "cannot scan the events directory %s: %s"
            % (events_dir, exc), EXIT_INTERNAL, {"path": str(events_dir)})
    states.sort(key=lambda item: item[0])
    return states


def _read_event_chunk(path, offset):
    """Read from *offset*; return ``(complete_lines, new_offset)``.

    Only whole lines are consumed: a concurrent append that left a partial line
    at EOF is re-read on the next refresh instead of being cached as garbage.
    """
    try:
        with open(str(path), "rb") as handle:
            handle.seek(offset)
            raw = handle.read()
    except OSError:
        return b"", offset
    cut = raw.rfind(b"\n")
    if cut < 0:
        return b"", offset
    chunk = raw[:cut + 1]
    return chunk, offset + len(chunk)


def _parse_event_lines(chunk):
    events = []
    for line in chunk.decode("utf-8", "replace").splitlines():
        if not line.strip():
            continue
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        if isinstance(doc, dict):
            events.append(doc)
    return events


_EVENT_TAIL_BYTES = 256


def _event_tail_hash(path, consumed):
    """sha256 of the last <=256 cached bytes, used to prove a prefix is intact.

    Appending only extends the file, so the bytes before the cached offset must
    still hash the same. A rewrite (even one that keeps a same-looking size, e.g.
    newline style changes) alters the tail and forces a full rebuild instead of
    being mistaken for an append.
    """
    start = max(0, consumed - _EVENT_TAIL_BYTES)
    try:
        with open(str(path), "rb") as handle:
            handle.seek(start)
            raw = handle.read(consumed - start)
    except OSError:
        return None
    return hashlib.sha256(raw).hexdigest()


def _empty_event_index():
    return {"files": {}, "last": {}, "series": {}, "count": 0}


def _index_events(index, events):
    for event in events:
        agent = event.get("agent_id")
        agent = agent if isinstance(agent, str) else ""
        index["last"][agent] = event
        try:
            epoch = parse_ts(event.get("ts")).timestamp()
        except (TypeError, ValueError):
            epoch = None
        index["series"].setdefault(agent, []).append((epoch, event.get("type")))
        index["count"] += 1


def _event_scan_full(events_dir, states):
    index = _empty_event_index()
    for name, _size, mtime_ns in states:
        path = events_dir / name
        chunk, consumed = _read_event_chunk(path, 0)
        index["files"][name] = {"size": consumed, "mtime_ns": mtime_ns,
                                "tail_hash": _event_tail_hash(path, consumed)}
        if chunk:
            _index_events(index, _parse_event_lines(chunk))
    return index


def _event_index_matches(index, states):
    files = index["files"]
    if set(files) != {name for name, _size, _mtime in states}:
        return False
    for name, size, mtime_ns in states:
        cached = files[name]
        if cached["size"] != size or cached["mtime_ns"] != mtime_ns:
            return False
    return True


def _event_index_can_append(events_dir, index, states):
    """True only when the newest day file grew and its cached prefix is intact."""
    names = [name for name, _size, _mtime in states]
    if set(index["files"]) != set(names):
        return False
    changed = []
    for position, (name, size, mtime_ns) in enumerate(states):
        cached = index["files"][name]
        if cached["size"] != size or cached["mtime_ns"] != mtime_ns:
            changed.append(position)
    if not changed:
        return True
    if changed != [len(states) - 1]:
        return False
    name, size, _mtime = states[-1]
    cached = index["files"][name]
    if size <= cached["size"]:
        return False
    return _event_tail_hash(events_dir / name, cached["size"]) == cached["tail_hash"]


def _event_index(pdir):
    """Return the process-local event index for *pdir*, refreshing if stale."""
    events_dir = pathlib.Path(pdir) / "board" / "events"
    key = _event_index_key(pdir)
    states = _event_file_states(events_dir)
    with _EVENT_INDEX_LOCK:
        index = _EVENT_INDEX.get(key)
        if index is not None and _event_index_matches(index, states):
            return index
        if (index is not None
                and _event_index_can_append(events_dir, index, states)):
            for name, size, mtime_ns in states:
                path = events_dir / name
                cached = index["files"].get(name)
                if (cached is not None and cached["size"] == size
                        and cached["mtime_ns"] == mtime_ns):
                    continue
                offset = cached["size"] if cached is not None else 0
                chunk, consumed = _read_event_chunk(path, offset)
                if chunk:
                    _index_events(index, _parse_event_lines(chunk))
                index["files"][name] = {
                    "size": consumed, "mtime_ns": mtime_ns,
                    "tail_hash": _event_tail_hash(path, consumed)}
            return index
        index = _event_scan_full(events_dir, states)
        if key not in _EVENT_INDEX and len(_EVENT_INDEX) >= _EVENT_INDEX_MAX_PROJECTS:
            _EVENT_INDEX.pop(next(iter(_EVENT_INDEX)), None)
        _EVENT_INDEX[key] = index
        return index


def _event_index_note_append(pdir, event, path, line_bytes):
    """Fold one just-appended line into the cached index (append fast path)."""
    key = _event_index_key(pdir)
    with _EVENT_INDEX_LOCK:
        index = _EVENT_INDEX.get(key)
        if index is None:
            return
        name = path.name
        try:
            stat = path.stat()
        except OSError:
            _EVENT_INDEX.pop(key, None)
            return
        cached = index["files"].get(name)
        if cached is None:
            # A brand-new day file is acceptable only at the end of the file
            # order; anything else means the index is out of date.
            if index["files"] and name <= max(index["files"]):
                _EVENT_INDEX.pop(key, None)
                return
        elif cached["size"] != stat.st_size - line_bytes:
            # Another writer touched the file (or our cache was behind already):
            # drop the cache and let the next refresh rebuild it.
            _EVENT_INDEX.pop(key, None)
            return
        tail_hash = _event_tail_hash(path, stat.st_size)
        if tail_hash is None:
            _EVENT_INDEX.pop(key, None)
            return
        _index_events(index, [event])
        index["files"][name] = {"size": stat.st_size,
                                "mtime_ns": stat.st_mtime_ns,
                                "tail_hash": tail_hash}


def _event_series_count(index, agent_id, seconds, exclude_exempt=False):
    """Count *agent_id*'s events inside the last *seconds* (index view)."""
    now_epoch = now_utc().timestamp()
    series = index["series"].get(agent_id) or ()
    count = 0
    for epoch, event_type in reversed(series):
        if exclude_exempt and event_type in EVENT_RATE_EXEMPT:
            continue
        if epoch is None:
            continue
        if (now_epoch - epoch) > seconds:
            break
        count += 1
    return count


def last_event_for_agent(pdir, agent_id):
    """Last event (any type) recorded for *agent_id*, or None.

    Served from the SW-6 index; the returned copy cannot mutate the cache.
    """
    with _EVENT_INDEX_LOCK:
        event = _event_index(pdir)["last"].get(agent_id)
        return copy.deepcopy(event) if isinstance(event, dict) else None


def count_agent_events_since(pdir, agent_id, seconds=60, exclude_exempt=False):
    """Count events by *agent_id* in the last *seconds*.

    ``exclude_exempt=True`` skips EVENT_RATE_EXEMPT types, so a burst of
    exempt events (task.completed, delivery.verified, ...) does not consume the
    rate budget that is meant to limit chatty progress/status events. Served
    from the SW-6 index (same semantics as the previous full-file scan).
    """
    with _EVENT_INDEX_LOCK:
        index = _event_index(pdir)
        return _event_series_count(index, agent_id, seconds, exclude_exempt)


def append_event(pdir, event, config=None):
    """Append one event under the ``events`` lock (fsync, append-only).

    Heartbeat dedupe and the per-agent rate limit read the SW-6 incremental
    index instead of re-parsing every event file under the lock.
    """
    config = config or DEFAULT_CONFIG
    pdir = pathlib.Path(pdir)
    errors = validate_doc("event", event)
    if errors:
        raise SwarmError("SCHEMA_INVALID",
                         "event is invalid: %s" % "; ".join(errors[:5]),
                         EXIT_USAGE, {"errors": errors})
    with lock(pdir, "events", timeout=lock_timeout_of(config),
              stale_seconds=stale_lock_of(config)):
        index = _event_index(pdir)
        if event.get("type") == "agent.heartbeat":
            previous = index["last"].get(event.get("agent_id"))
            if previous and previous.get("type") == "agent.heartbeat":
                try:
                    delta = (parse_ts(event.get("ts"))
                             - parse_ts(previous.get("ts"))).total_seconds()
                except ValueError:
                    delta = 999
                if 0 <= delta < 60:
                    return None
        if event.get("type") not in EVENT_RATE_EXEMPT:
            try:
                limit = int(config_get(config, "defaults.max_events_per_minute", 40))
            except (TypeError, ValueError):
                limit = 40
            if _event_series_count(index, event.get("agent_id"), 60,
                                   exclude_exempt=True) >= limit:
                raise SwarmError(
                    "BUDGET_EXCEEDED",
                    "event rate limit hit for agent %s (%d events/minute)"
                    % (event.get("agent_id"), limit),
                    EXIT_POLICY,
                    {"agent_id": event.get("agent_id"), "limit": limit})
        path = events_day_path(pdir, event.get("ts"))
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json_compact(event) + "\n"
        line_bytes = len(line.encode("utf-8"))
        with open(path, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
        _event_index_note_append(pdir, event, path, line_bytes)
    return event


def emit_event(pdir, project_id, agent_id, client, session_id, event_type,
               summary, task_id=None, details=None, evidence=None,
               config=None):
    """Build, validate and append one event; returns the doc or None (dedupe)."""
    if event_type not in EVENT_TYPES:
        raise SwarmError("SEMANTIC_INVALID",
                         "unknown event type %r" % event_type,
                         EXIT_USAGE, {"type": event_type})
    ts = ts_str()
    event = {
        "event_id": event_id(ts),
        "project_id": project_id,
        "ts": ts,
        "agent_id": agent_id,
        "client": client,
        "session_id": session_id or "",
        "type": event_type,
        "task_id": task_id,
        "summary": (summary or "")[:400],
        "details": details or {},
        "evidence": list(evidence or []),
    }
    return append_event(pdir, event, config)


# --------------------------------------------------------------------------- #
# Write-ahead intent journal (v1.10, borrowed from dsh-superagent's
# "stored work": persist the intent before the side effects, execute after)
# --------------------------------------------------------------------------- #
# A multi-step mutation (allocate side files, then CAS the task, then retire a
# claim) cannot be made atomic across files. The commands already roll back on
# *exceptions*; the intent journal covers the *crash* case: the process dies
# between the side effect and the completing CAS, leaving orphan files with no
# code path that remembers them. Pattern: ``begin_intent`` writes
# ``<project>/.pending/<key>.json`` (O_EXCL) describing the files the command
# is about to create and the state the task must reach; the command runs; the
# ``finish_intent`` unlink happens only after the completing write succeeds.
# Whatever survives in ``.pending`` marks a crashed command; ``swarm.py
# recover`` decides per intent: when the task never reached ``expect_status``
# the listed files are provably unreferenced orphans and are removed (generic
# rollback), otherwise the command actually completed and only the journal
# entry is cleared. ``.pending`` is excluded from lint, exactly like
# ``board/plan.lease.json``.

def pending_dir(pdir):
    return pathlib.Path(pdir) / ".pending"


def intent_path(pdir, key):
    return pending_dir(pdir) / ("%s.json" % key)


def begin_intent(pdir, key, doc):
    """Record the intent ``doc`` under ``key`` before side effects run.

    Creates ``.pending/<key>.json`` exclusively; an existing entry with the
    same key is returned as-is (idempotent for retried commands). ``doc``
    conventionally carries ``command``, ``agent_id``, ``task_id``,
    ``files`` (paths relative to the project, created by this command) and
    ``expect_status`` (the task status that proves completion).
    """
    pdir = pathlib.Path(pdir)
    directory = pending_dir(pdir)
    directory.mkdir(parents=True, exist_ok=True)
    payload = dict(doc)
    payload.setdefault("intent_key", key)
    payload.setdefault("created_at", ts_str())
    path = intent_path(pdir, key)
    if path.is_file():
        return read_json(path)
    try:
        return create_json_exclusive(path, payload)
    except FileExistsError:
        return read_json(path)


def finish_intent(pdir, key):
    """Clear a completed intent; a missing entry is not an error."""
    try:
        intent_path(pdir, key).unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass


def update_intent(pdir, key, patch):
    """Merge *patch* into a live intent (e.g. record allocated file names).

    Only the owning command writes its key, and it does so while holding the
    lock it allocated under, so a plain read-merge-write is sufficient here.
    """
    path = intent_path(pdir, key)
    if not path.is_file():
        return None
    doc = read_json(path)
    doc.update(patch)
    write_json(path, doc)
    return doc


def new_intent_key(prefix):
    """Collision-free intent key: ``<prefix>-<basicts>-<pid>-<hex6>``."""
    return "%s-%s-%s-%s" % (prefix, basic_ts(), os.getpid(),
                            secrets.token_hex(3))


def list_intents(pdir):
    """All surviving (crashed or in-flight) intents, oldest first."""
    directory = pending_dir(pdir)
    if not directory.is_dir():
        return []
    docs = []
    for path in sorted(directory.glob("*.json")):
        try:
            docs.append(read_json(path))
        except SwarmError:
            docs.append({"intent_key": path.stem, "unreadable": True,
                         "path": str(path.name)})
    docs.sort(key=lambda d: str(d.get("created_at") or ""))
    return docs


def recover_intents(pdir, now=None):
    """Resolve surviving intents; safe to run at any time (read + rollback).

    For each intent whose ``task_id`` exists: when the task's status equals
    ``expect_status`` (or the task references one of ``files``), the command
    completed and only the journal entry is cleared. Otherwise every listed
    file that still exists and is unreferenced is removed, the entry is
    cleared, and the action is reported. Intents without ``files``/``task_id``
    are only reported. Returns a report dict; callers emit the event.
    """
    pdir = pathlib.Path(pdir)
    report = {"cleared": 0, "rolled_back": 0, "reported": 0, "actions": []}
    for doc in list_intents(pdir):
        key = doc.get("intent_key")
        files = [str(f) for f in (doc.get("files") or [])]
        task_id = doc.get("task_id")
        expect = doc.get("expect_status")
        action = {"intent": key, "files_removed": [], "action": "cleared"}
        task = None
        if task_id:
            try:
                task = read_task(pdir, task_id)
            except SwarmError:
                task = None
        referenced = False
        if task is not None:
            if expect and task.get("status") == expect:
                referenced = True
            result_ref = ((task.get("result") or {}).get("delivery_id")
                          if isinstance(task.get("result"), dict) else None)
            for f in files:
                if result_ref and result_ref in f:
                    referenced = True
                if task.get("task_id") == pathlib.Path(f).stem:
                    # the task file itself is never an orphan
                    referenced = True
        if referenced:
            finish_intent(pdir, key)
            report["cleared"] += 1
            report["actions"].append(action)
            continue
        rolled = False
        for rel in files:
            target = pdir / rel
            if not target.is_file():
                continue
            stem = pathlib.Path(rel).stem
            try:
                if task is not None and stem == task_id:
                    continue  # never remove the task document itself
            except SwarmError:
                pass
            try:
                target.unlink()
                action["files_removed"].append(rel)
                rolled = True
            except OSError:
                pass
        if files and rolled:
            action["action"] = "rolled_back"
            report["rolled_back"] += 1
        elif not files:
            action["action"] = "reported"
            report["reported"] += 1
        else:
            # files listed but none existed/removed: treat as completed
            action["action"] = "cleared"
            report["cleared"] += 1
        finish_intent(pdir, key)
        report["actions"].append(action)
    return report


# --------------------------------------------------------------------------- #
# CLI plumbing
# --------------------------------------------------------------------------- #

class Result(object):
    """Return value of a CLI handler."""

    __slots__ = ("command", "project_id", "data", "lines")

    def __init__(self, command, project_id=None, data=None, lines=None):
        self.command = command
        self.project_id = project_id
        self.data = {} if data is None else data
        self.lines = [] if lines is None else lines


class _Parser(argparse.ArgumentParser):
    """argparse that reports usage errors as SwarmError (JSON-safe, exit 2)."""

    def error(self, message):
        raise SwarmError("USAGE", message, EXIT_USAGE)


# --------------------------------------------------------------------------- #
# v1.14 handover: checkpoints, yield/resume, fatigue (skill optimization)
#
# Rationale: an Agent's compute is an LLM. When that LLM is rate limited or out
# of balance the Agent dies holding an ``in_progress`` task and a live lease,
# and whoever takes over restarts from zero. This layer records structured
# progress/context every lease cycle, and lets a task be yielded (voluntarily or
# by a watchdog) together with a resume bundle the next Agent can act on.
# --------------------------------------------------------------------------- #

HANDOVER_REASONS = (
    "rate_limited", "quota_exhausted", "model_error", "inferred_stale", "other",
)
WATCHDOG_ACTOR = "system:watchdog"
CHECKPOINT_REQUIRED_FIELDS = (
    "task_id", "agent_id", "seq", "ts", "done", "remaining", "next_step",
    "workspace",
)


def checkpoints_root(pdir):
    return pathlib.Path(pdir) / "board" / "checkpoints"


def checkpoint_dir(pdir, task_id):
    return checkpoints_root(pdir) / require_id(task_id, TASK_ID_RE, "task")


def checkpoint_files(pdir, task_id):
    directory = checkpoint_dir(pdir, task_id)
    if not directory.is_dir():
        return []
    return sorted(path for path in directory.glob("*.json") if path.is_file())


def checkpoint_path(pdir, task_id, seq):
    return checkpoint_dir(pdir, task_id) / ("%04d.json" % int(seq))


def next_checkpoint_seq(pdir, task_id):
    files = checkpoint_files(pdir, task_id)
    if not files:
        return 1
    try:
        return int(files[-1].stem) + 1
    except (TypeError, ValueError):
        return len(files) + 1


def latest_checkpoint(pdir, task_id):
    files = checkpoint_files(pdir, task_id)
    for path in reversed(files):
        try:
            return read_json(path)
        except SwarmError:
            continue
    return None


def latest_checkpoint_path(pdir, task_id):
    files = checkpoint_files(pdir, task_id)
    return files[-1] if files else None


def checkpoint_age_seconds(pdir, task_id, now=None):
    doc = latest_checkpoint(pdir, task_id)
    if not doc:
        return None
    try:
        moment = parse_ts(doc.get("ts"))
    except (TypeError, ValueError):
        return None
    current = now or now_utc()
    return max(0.0, (current - moment).total_seconds())


def handovers_root(pdir):
    return pathlib.Path(pdir) / "handovers"


def handover_bundle_dir(pdir, task_id):
    return handovers_root(pdir) / require_id(task_id, TASK_ID_RE, "task")


def handover_bundles(pdir, task_id):
    directory = handover_bundle_dir(pdir, task_id)
    if not directory.is_dir():
        return []
    return sorted(path for path in directory.glob("*.json") if path.is_file())


def latest_handover(pdir, task_id):
    for path in reversed(handover_bundles(pdir, task_id)):
        try:
            return read_json(path)
        except SwarmError:
            continue
    return None


def handover_attempt(pdir, task_id):
    """1-based attempt counter: the number of previous yields plus one."""
    return len(handover_bundles(pdir, task_id)) + 1


def checkpoint_problems(doc):
    """Required-field check for a checkpoint document (empty list == valid)."""
    if not isinstance(doc, dict):
        return ["checkpoint must be a JSON object"]
    problems = []
    for key in CHECKPOINT_REQUIRED_FIELDS:
        if key not in doc:
            problems.append("missing %s" % key)
            continue
        value = doc.get(key)
        if value is None or value == "":
            problems.append("empty %s" % key)
        elif isinstance(value, (list, dict)) and not value:
            problems.append("empty %s" % key)
    if doc.get("done") is not None and not isinstance(doc.get("done"), list):
        problems.append("done must be a list")
    if doc.get("remaining") is not None and not isinstance(doc.get("remaining"), list):
        problems.append("remaining must be a list")
    workspace = doc.get("workspace")
    if workspace is not None and not isinstance(workspace, dict):
        problems.append("workspace must be an object")
    return problems


def build_resume_brief(doc, max_chars=300):
    """A <=max_chars brief that lets the next Agent start at the next step."""
    if not isinstance(doc, dict):
        return ""
    parts = []
    done = [str(item) for item in (doc.get("done") or [])][:4]
    remaining = [str(item) for item in (doc.get("remaining") or [])][:4]
    if done:
        parts.append("done: " + "; ".join(done))
    if remaining:
        parts.append("remaining: " + "; ".join(remaining))
    next_step = doc.get("next_step")
    if next_step:
        parts.append("next: " + str(next_step))
    do_not_redo = [str(item) for item in (doc.get("do_not_redo") or [])][:3]
    if do_not_redo:
        parts.append("do-not-redo: " + "; ".join(do_not_redo))
    text = " | ".join(parts).strip()
    try:
        limit = max(60, int(max_chars or 300))
    except (TypeError, ValueError):
        limit = 300
    if len(text) > limit:
        text = text[: limit - 1] + "..."
    return text


def policy_of(project):
    value = (project or {}).get("policy")
    return dict(value) if isinstance(value, dict) else {}


def checkpoint_settings(project, config):
    """Resolved checkpoint/handover policy for one project."""
    policy = policy_of(project)

    def as_int(key, fallback):
        raw = policy.get(key)
        if raw is None:
            raw = config_get(config, "defaults." + key, fallback)
        try:
            return int(raw)
        except (TypeError, ValueError):
            return int(fallback)

    required = policy.get("require_checkpoint")
    if required is None:
        required = config_get(config, "defaults.require_checkpoint", True)
    return {
        "required": bool(required),
        "interval": as_int("checkpoint_interval_seconds", 600),
        "stale": as_int("checkpoint_stale_seconds", 600),
        "max_missing": as_int("max_checkpoint_misses", 3),
        "max_yields": as_int("max_yields_per_task", 2),
        "brief_chars": as_int("resume_brief_max_chars", 300),
    }


def write_checkpoint(pdir, project, agent, task_id, doc, config,
                     client="", session_id="", renew_lease=0, token=None):
    """Validate, number and persist one checkpoint; optionally renew the lease."""
    task = read_task(pdir, task_id)
    settings = checkpoint_settings(project, config)
    document = dict(doc or {})
    document["task_id"] = task_id
    document["agent_id"] = agent
    document["seq"] = next_checkpoint_seq(pdir, task_id)
    document["ts"] = ts_str()
    if client and not document.get("client"):
        document["client"] = client
    if not document.get("attempt"):
        document["attempt"] = handover_attempt(pdir, task_id)
    if not document.get("status"):
        document["status"] = task.get("status") or "in_progress"
    problems = checkpoint_problems(document)
    if problems:
        raise SwarmError(
            "CHECKPOINT_INCOMPLETE",
            "checkpoint for %s is missing required fields: %s"
            % (task_id, "; ".join(problems)),
            EXIT_USAGE,
            {"task_id": task_id, "problems": problems})
    validate_doc("checkpoint", document)
    path = checkpoint_path(pdir, task_id, document["seq"])
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, document)
    emit_event(
        pdir, project["project_id"], agent, client, session_id,
        "task.checkpoint",
        "checkpoint %s#%d" % (task_id, document["seq"]),
        task_id=task_id,
        details={"seq": document["seq"],
                 "attempt": document.get("attempt"),
                 "next_step": str(document.get("next_step") or "")[:200],
                 "workspace": str((document.get("workspace") or {}).get("path") or "")[:200]},
        config=config)
    result = {"checkpoint": document,
              "path": str(path.relative_to(pathlib.Path(pdir))).replace("\\", "/"),
              "interval_seconds": settings["interval"]}
    if renew_lease:
        result["claim"] = renew_live_claim(
            pdir, project["project_id"], agent, client, session_id, task_id,
            int(renew_lease), config, token=token)
    return result


def checkpoint_misses(pdir, task_id):
    """Consecutive renews without a checkpoint (derived from the event log)."""
    count = 0
    for event in iter_events(pdir):
        if event.get("task_id") != task_id:
            continue
        event_type = event.get("type")
        if event_type == "task.checkpoint":
            count = 0
        elif event_type == "task.progress" and (event.get("details") or {}).get(
                "checkpoint_missing"):
            count += 1
    return count


def renew_with_checkpoint(pdir, project, agent, client, session_id, task_id,
                          lease_seconds, config, token=None,
                          checkpoint_doc=None):
    """v1.14 renew: a renew is also a progress record (or it is flagged)."""
    if checkpoint_doc:
        written = write_checkpoint(pdir, project, agent, task_id,
                                   checkpoint_doc, config, client=client,
                                   session_id=session_id)
        claim = renew_live_claim(pdir, project["project_id"], agent, client,
                                 session_id, task_id, lease_seconds, config,
                                 token=token)
        return {"claim": claim, "checkpoint": written["checkpoint"],
                "checkpoint_missing": False, "misses": 0,
                "required": True}

    settings = checkpoint_settings(project, config)
    claim = renew_live_claim(pdir, project["project_id"], agent, client,
                             session_id, task_id, lease_seconds, config,
                             token=token)
    if not settings["required"]:
        return {"claim": claim, "checkpoint_missing": False, "misses": 0,
                "required": False}

    misses = checkpoint_misses(pdir, task_id) + 1
    if misses >= settings["max_missing"]:
        raise SwarmError(
            "CHECKPOINT_REQUIRED",
            "%s has been renewed %d times without a checkpoint; run "
            "handover.py checkpoint --task %s --file <ckpt.json> first"
            % (task_id, misses, task_id),
            EXIT_POLICY,
            {"task_id": task_id, "misses": misses,
             "max_misses": settings["max_missing"]})
    emit_event(
        pdir, project["project_id"], agent, client, session_id,
        "task.progress",
        "renewed %s without a checkpoint (%d/%d)"
        % (task_id, misses, settings["max_missing"]),
        task_id=task_id,
        details={"checkpoint_missing": True, "misses": misses,
                 "max_misses": settings["max_missing"]},
        config=config)
    return {"claim": claim, "checkpoint_missing": True, "misses": misses,
            "required": True}


def yield_task(pdir, project, agent, client, session_id, task_id, reason,
               config, token=None, resume_after=None, by=None, force=False,
               checkpoint_doc=None):
    """Hand a held task back to the pool with a resume bundle (v1.14)."""
    reason = str(reason or "").strip()
    if reason not in HANDOVER_REASONS:
        raise SwarmError(
            "USAGE", "unknown handover reason %r" % reason, EXIT_USAGE,
            {"allowed": list(HANDOVER_REASONS)})
    settings = checkpoint_settings(project, config)
    actor = by or agent
    project_id = project["project_id"]
    claim_file = claim_path(pdir, task_id)
    if not claim_file.is_file():
        raise SwarmError("LEASE_LOST", "%s has no live claim" % task_id,
                         EXIT_CONFLICT, {"task_id": task_id})
    task = read_task(pdir, task_id)
    with lock(pdir, "task-{}".format(task_id),
              timeout=lock_timeout_of(config),
              stale_seconds=stale_lock_of(config)):
        claim = read_json(claim_file)
        if token and claim.get("fencing_token") != token:
            raise SwarmError(
                "LEASE_LOST",
                "fencing token mismatch for %s (presented %r, live %r)"
                % (task_id, token, claim.get("fencing_token")),
                EXIT_CONFLICT,
                {"task_id": task_id, "presented": token,
                 "live": claim.get("fencing_token")})
        holder = claim.get("agent_id")
        if not force and holder != agent:
            raise SwarmError(
                "CLAIM_TAKEN", "%s is held by %s, not %s"
                % (task_id, holder, agent),
                EXIT_CONFLICT,
                {"task_id": task_id, "holder": holder, "actor": agent})
        status = task.get("status")
        if status not in ("claimed", "in_progress"):
            raise SwarmError(
                "TASK_NOT_YIELDABLE",
                "cannot yield %s while it is %r" % (task_id, status),
                EXIT_USAGE, {"task_id": task_id, "status": status})
        yields_so_far = len(handover_bundles(pdir, task_id))
        if yields_so_far >= settings["max_yields"] and not force:
            raise SwarmError(
                "YIELD_LIMIT_REACHED",
                "%s has already been yielded %d time(s); split it or ask a "
                "human (validate_task.py split)" % (task_id, yields_so_far),
                EXIT_POLICY,
                {"task_id": task_id, "yields": yields_so_far,
                 "max_yields": settings["max_yields"]})
        if checkpoint_doc:
            write_checkpoint(pdir, project, holder, task_id, checkpoint_doc,
                             config, client=claim.get("client") or client,
                             session_id=session_id)
        latest = latest_checkpoint(pdir, task_id)
        if latest is None and not force:
            raise SwarmError(
                "HANDOVER_INCOMPLETE",
                "refusing to yield %s without a checkpoint; run "
                "handover.py checkpoint --task %s --file <ckpt.json> first"
                % (task_id, task_id),
                EXIT_USAGE, {"task_id": task_id})
        attempt = yields_so_far + 1
        brief = build_resume_brief(latest or {}, settings["brief_chars"])
        yielded_at = ts_str()
        bundle = {
            "task_id": task_id,
            "project_id": project_id,
            "from_agent": holder,
            "from_client": claim.get("client") or client,
            "yielded_by": actor,
            "reason": reason,
            "yielded_at": yielded_at,
            "attempt": attempt,
            "resume_brief": brief,
            "checkpoint": latest or {},
            "workspace": (latest or {}).get("workspace") or {},
            "do_not_redo": (latest or {}).get("do_not_redo") or [],
            "open_questions": (latest or {}).get("open_questions") or [],
            "context_handles": (latest or {}).get("context_handles") or {},
            "resume_after": (ts_add(yielded_at, resume_after)
                             if resume_after else None),
        }
        validate_doc("handover", bundle)
        bundle_dir = handover_bundle_dir(pdir, task_id)
        bundle_dir.mkdir(parents=True, exist_ok=True)
        stamp = yielded_at.replace("-", "").replace(":", "")
        # attempt in the name: two yields inside one second must not overwrite
        bundle_path = bundle_dir / ("%s-a%d.json" % (stamp, attempt))
        write_json(bundle_path, bundle)
        archived = copy.deepcopy(claim)
        archived["yield_reason"] = reason
        archived["yielded_by"] = actor
        archive_claim(pdir, archived, "yielded")
        claim_file.unlink()
        merged = copy.deepcopy(task)
        merged["status"] = "ready"
        merged["claim"] = None
        write_json_versioned(task_path(pdir, task_id), merged,
                             task.get("version"))
    update_agent_tasks(pdir, holder, remove=task_id)
    emit_event(
        pdir, project_id, holder, claim.get("client") or client, session_id,
        "task.yielded",
        "yielded %s: %s" % (task_id, reason),
        task_id=task_id,
        details={"reason": reason, "yielded_by": actor,
                 "from_agent": holder, "attempt": attempt,
                 "fencing_token": claim.get("fencing_token"),
                 "resume_after": bundle["resume_after"],
                 "resume_brief": brief},
        config=config)
    if actor == WATCHDOG_ACTOR:
        emit_event(
            pdir, project_id, holder, claim.get("client") or client, session_id,
            "agent.fatigued",
            "%s inferred stale: no checkpoint within %ds"
            % (holder, settings["stale"]),
            task_id=task_id,
            details={"client": claim.get("client") or client,
                     "agent_id": holder, "reason": reason,
                     "inferred": True,
                     "stale_seconds": settings["stale"]},
            config=config)
    if attempt >= settings["max_yields"]:
        emit_event(
            pdir, project_id, holder, claim.get("client") or client, session_id,
            "task.at_risk",
            "%s has been yielded %d times; split it or ask a human"
            % (task_id, attempt - 1),
            task_id=task_id,
            details={"task_id": task_id, "yields": attempt - 1},
            config=config)
    return {"task_id": task_id, "from": status, "to": "ready",
            "reason": reason, "yielded_by": actor,
            "attempt": attempt, "resume_brief": brief,
            "bundle": bundle_path.name,
            "resume_after": bundle["resume_after"]}


def resume_bundle(pdir, task_id):
    """The bundle an incoming Agent should read before touching the task."""
    bundle = latest_handover(pdir, task_id)
    if bundle is None:
        return None
    resumed = {
        "task_id": task_id,
        "from_agent": bundle.get("from_agent"),
        "reason": bundle.get("reason"),
        "attempt": (bundle.get("attempt") or 1) + 1,
        "resume_brief": bundle.get("resume_brief") or "",
        "next_step": (bundle.get("checkpoint") or {}).get("next_step"),
        "workspace": bundle.get("workspace") or {},
        "do_not_redo": bundle.get("do_not_redo") or [],
        "open_questions": bundle.get("open_questions") or [],
        "context_handles": bundle.get("context_handles") or {},
    }
    return resumed


def task_handover_state(pdir, task_id, config=None, now=None):
    """Compact handover status for one task (used by ``handover status``)."""
    settings = checkpoint_settings({}, config or {})
    age = checkpoint_age_seconds(pdir, task_id, now)
    latest = latest_checkpoint(pdir, task_id)
    return {
        "task_id": task_id,
        "checkpoint_seq": (latest or {}).get("seq"),
        "checkpoint_age_seconds": (None if age is None else round(age, 1)),
        "checkpoint_stale": (None if age is None else age > settings["stale"]),
        "attempt": handover_attempt(pdir, task_id),
        "yields": len(handover_bundles(pdir, task_id)),
        "next_step": (latest or {}).get("next_step"),
    }


def watchdog_scan(pdir, project, config, dry_run=False, now=None,
                  stale_seconds=None):
    """Yield tasks whose holder stopped checkpointing (v1.14 watchdog)."""
    settings = checkpoint_settings(project, config)
    threshold = int(stale_seconds or settings["stale"])
    current = now or now_utc()
    actions = []
    claims = list(live_claims(pdir))
    for claim in claims:
        task_id = claim.get("task_id")
        if not task_id:
            continue
        try:
            task = read_task(pdir, task_id)
        except SwarmError:
            continue
        if task.get("status") not in ("claimed", "in_progress"):
            continue
        age = checkpoint_age_seconds(pdir, task_id, current)
        if age is None:
            claimed_at = claim.get("claimed_at") or claim.get("ts")
            try:
                age = max(0.0, (current - parse_ts(claimed_at)).total_seconds())
            except (TypeError, ValueError):
                age = threshold + 1
        if age <= threshold:
            continue
        action = {"task_id": task_id, "agent_id": claim.get("agent_id"),
                  "client": claim.get("client"),
                  "checkpoint_age_seconds": round(age, 1),
                  "threshold_seconds": threshold}
        if dry_run:
            action["action"] = "would-yield"
        else:
            try:
                result = yield_task(
                    pdir, project, claim.get("agent_id"), claim.get("client"),
                    "", task_id, "inferred_stale", config,
                    by=WATCHDOG_ACTOR, force=True)
                action["action"] = "yielded"
                action["attempt"] = result.get("attempt")
            except SwarmError as error:
                action["action"] = "skipped"
                action["error"] = {"code": error.code,
                                   "message": error.message}
        actions.append(action)
    return {"project_id": project.get("project_id"),
            "threshold_seconds": threshold,
            "checked": len(claims),
            "actions": actions}


def add_common_args(parser, suppressed=False):
    default = argparse.SUPPRESS if suppressed else None
    flag_default = argparse.SUPPRESS if suppressed else False
    parser.add_argument("--home", default=default, metavar="PATH",
                        help="swarm home override")
    parser.add_argument("--project", default=default, metavar="PROJECT_ID",
                        help="project id")
    parser.add_argument("--agent", default=default, metavar="AGENT_ID",
                        help="acting agent id (env AGENT_SWARM_AGENT)")
    parser.add_argument("--client", default=default, metavar="NAME",
                        help="client name (env AGENT_SWARM_CLIENT)")
    parser.add_argument("--session", default=default, metavar="ID",
                        help="session id (env AGENT_SWARM_SESSION)")
    parser.add_argument("--trace-id", dest="trace_id", default=default,
                        metavar="ID",
                        help="v1.15: opaque correlation id echoed into events "
                             "(env AGENT_SWARM_TRACE_ID)")
    parser.add_argument("--json", action="store_true", default=flag_default,
                        help="machine-readable stdout")
    parser.add_argument("--quiet", action="store_true", default=flag_default,
                        help="suppress human output")


def common_parent_parser():
    parent = argparse.ArgumentParser(add_help=False)
    add_common_args(parent, suppressed=True)
    return parent


def make_parser(prog, description):
    parser = _Parser(prog=prog, description=description,
                     formatter_class=argparse.RawDescriptionHelpFormatter)
    add_common_args(parser)
    return parser


def add_subcommand(subparsers, name, help_text, description=None):
    return subparsers.add_parser(name, help=help_text,
                                 description=description or help_text,
                                 parents=[common_parent_parser()])


def _project_from_cwd():
    candidate = pathlib.Path.cwd() / "PROJECT.json"
    if candidate.is_file():
        try:
            doc = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if isinstance(doc, dict) and doc.get("project_id"):
            return doc["project_id"]
    return None


class Ctx(object):
    """Parsed common flags plus resolved home/project/agent/client/session."""

    def __init__(self, args, script):
        self.script = script
        self.home, self.home_source, self.home_hint = resolve_home_detail(
            getattr(args, "home", None))
        self.project_id = (getattr(args, "project", None)
                           or os.environ.get("AGENT_SWARM_PROJECT")
                           or _project_from_cwd())
        # Agent id 严格小写（契约 A-<client>-<slug>）。实测真实分发里客户端会用主机名
        # 生成 `A-pi-DESKTOP-5MIDA13`，大写被拒成 SEMANTIC_INVALID，白烧一轮还可能让
        # 进程提前退出 —— 这里统一小写化，别让格式问题变成"没交参选方案"。
        self.agent_id = normalize_agent_id(getattr(args, "agent", None)
                                           or os.environ.get("AGENT_SWARM_AGENT"))
        # A13: --client -> AGENT_SWARM_CLIENT -> agents/<agent>.client -> other
        # 控制台注入的 AGENT_SWARM_CLIENT 是权威身份。实测 qoder 会显式传 --client other
        # （通用 fallback），但 env 里是具体的 qoder —— 此时以 env 为准，否则 qoder 永远
        # 被归成 other，选举/计票/参与者表里认不出它。命令行给了具体客户端时仍尊重命令行。
        _flag = getattr(args, "client", None)
        _env = os.environ.get("AGENT_SWARM_CLIENT")
        if (_env and normalize_client(_env) != "other"
                and normalize_client(_flag or "") == "other"):
            self._client_flag = _env
        else:
            self._client_flag = _flag or _env
        self._client_cache = None
        self.session_id = (getattr(args, "session", None)
                           or os.environ.get("AGENT_SWARM_SESSION") or "")
        self.json_mode = bool(getattr(args, "json", False))
        self.quiet = bool(getattr(args, "quiet", False))
        self._config = None
        # v1.15: opaque correlation id from the console; no behaviour depends on it.
        self.trace_id = (getattr(args, "trace_id", None)
                         or os.environ.get("AGENT_SWARM_TRACE_ID") or "")

    @property
    def client(self):
        if self._client_cache is not None:
            return self._client_cache
        value = self._client_flag
        if not value and self.project_id and self.agent_id:
            try:
                doc = read_agent(project_dir(self.home, self.project_id),
                                 self.agent_id)
                if doc and doc.get("client"):
                    value = doc["client"]
            except (SwarmError, OSError):
                value = None
        self._client_cache = normalize_client(value or "other")
        return self._client_cache

    @property
    def config(self):
        if self._config is None:
            self._config = load_config(self.home)
        return self._config

    def require_project_id(self):
        if not self.project_id:
            raise SwarmError(
                "USAGE",
                "--project is required (or set AGENT_SWARM_PROJECT, or run from "
                "a project directory)",
                EXIT_USAGE)
        return require_id(self.project_id, PROJECT_ID_RE, "project")

    def require_agent(self):
        if not self.agent_id:
            raise SwarmError(
                "USAGE",
                "--agent is required for mutating commands (or set "
                "AGENT_SWARM_AGENT)",
                EXIT_USAGE)
        return self.agent_id

    def project_path(self, require=True):
        if self.project_id is None and not require:
            return None
        return project_dir(self.home, self.require_project_id())

    def load_project_doc(self, validate=False):
        return load_project(self.home, self.require_project_id(), validate=validate)

    def pdir(self):
        return self.project_path(require=True)


def _command_name(script, subcommand, args=None):
    leaf = getattr(args, "pheromone_command", None) if args is not None else None
    if subcommand and leaf:
        return "%s.%s.%s" % (script, subcommand, leaf)
    if subcommand:
        return "%s.%s" % (script, subcommand)
    return script


def _emit_json(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _emit_error(command, error, json_mode, quiet):
    if json_mode:
        _emit_json({
            "ok": False,
            "command": command,
            "error": error.to_dict(),
        })
    elif not quiet:
        sys.stderr.write("ERROR [%s] %s\n" % (error.code, error.message))
        sys.stderr.flush()


def _configure_stdio():
    """A12: make stdio UTF-8-safe, independent of the console code page."""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass


def run(script, description, add_subcommands, handler, argv=None):
    """Parse argv, run handler, print the contract envelope and return exit code."""
    _configure_stdio()
    argv = list(sys.argv[1:] if argv is None else argv)
    json_mode = "--json" in argv
    quiet = "--quiet" in argv
    parser = make_parser(script, description)
    subparsers = parser.add_subparsers(dest="subcommand")
    add_subcommands(subparsers, parser)
    args = None
    command = script
    try:
        args = parser.parse_args(argv)
        command = _command_name(script, getattr(args, "subcommand", None), args)
        ctx = Ctx(args, script)
        json_mode = ctx.json_mode
        quiet = ctx.quiet
        result = handler(args, ctx)
        if result is None:
            result = Result(command, ctx.project_id, {}, [])
        # v1.13.8 lease-follows-liveness: any successful board touch by this
        # agent also renews its near-expiry live claims (best-effort; never
        # blocks the host command). A claim at 14:11 + a claim at 14:28 used
        # to leave the first lease expiring at 14:41 — exactly the P1-13.8
        # duplicated-work takeover.
        if ctx.agent_id and ctx.project_id:
            renewed, _lost = _liveness_auto_renew(
                ctx.pdir(), ctx.project_id, ctx.agent_id, ctx.client,
                ctx.session_id, ctx.config)
            if renewed and isinstance(result.data, dict):
                result.data.setdefault("auto_renewed", renewed)
        if json_mode:
            _emit_json({
                "ok": True,
                "command": result.command,
                "project_id": result.project_id,
                "data": result.data,
            })
        elif not quiet:
            for line in result.lines:
                sys.stdout.write(str(line) + "\n")
            sys.stdout.flush()
        return EXIT_OK
    except SwarmError as error:
        _emit_error(command, error, json_mode, quiet)
        return error.exit_code
    except BrokenPipeError:  # pragma: no cover
        return EXIT_OK
    except SystemExit:
        raise
    except Exception as error:  # noqa: BLE001 - internal errors are mapped
        if os.environ.get("AGENT_SWARM_DEBUG"):
            traceback.print_exc()
        wrapped = SwarmError("INTERNAL", "%s: %s" % (type(error).__name__, error),
                             EXIT_INTERNAL)
        _emit_error(command, wrapped, json_mode, quiet)
        return EXIT_INTERNAL
