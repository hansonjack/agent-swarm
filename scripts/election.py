#!/usr/bin/env python3
"""election.py — 预规划竞选制选举（平台/投票/封盘/组阁）与注意力路由。

设计：design-proposal-election-attention-final-20261103.md。

边界：
- 文件是权威；本模块只写 `board/election/**`、`PROJECT.json` 的 planner/election 字段、
  `plan.lease`（由 swarmlib 统一管理）。
- 竞选/投票/组阁期间任务板必须为空；由 validate_task 的首任务门配合。
- 不依赖第三方库。
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import secrets
from typing import Any

import swarmlib as lib

PHASE_NONE = "none"
PHASE_CAMPAIGN = "campaign"
PHASE_VOTE = "vote"
PHASE_SEALED = "sealed"
PHASE_INTEGRATING = "integrating"
PHASE_EXECUTION = "execution"
PHASE_OFF = "off"
PHASE_ABORTED = "aborted"
PHASES = (PHASE_NONE, PHASE_CAMPAIGN, PHASE_VOTE, PHASE_SEALED,
          PHASE_INTEGRATING, PHASE_EXECUTION, PHASE_OFF, PHASE_ABORTED)

# 平台评分的分项权重（可在控制台配置页调整）。分值即该项满分，总分上限 100。
DEFAULT_SCORE_WEIGHTS = {
    "outcomes": 20.0,     # 有目标 outcomes 就给满
    "acceptance": 10.0,   # 有验收标准就给满
    "task_count": 10.0,   # 任务数量：每个 1.5 分，上限 10
    "atomic": 20.0,       # 原子任务占比 × 20
    "deps": 15.0,         # 任务间无阻塞依赖给满，有依赖只给 2/3
    "risks": 10.0,        # 每个风险都有 mitigation 给满
    "rationale": 10.0,    # 有参选理由给满
}
SCORE_WEIGHT_KEYS = tuple(DEFAULT_SCORE_WEIGHTS)

DEFAULT_POLICY = {
    "mode": "auto",
    "campaign_window_seconds": 120,
    "vote_window_seconds": 30,
    "max_rounds": 3,
    "activity_window_seconds": 180,
    # 法定人数：到场客户端必须**严格大于** quorum_numerator/quorum_denominator
    # （默认 2/3）。人没到齐就不封盘，最多等到 campaign_max_seconds 兜底。
    "quorum_numerator": 2,
    "quorum_denominator": 3,
    "campaign_max_seconds": 900,
    "quorum_poll_seconds": 30,
    "roster_ttl_seconds": 1800,
    # 封盘后给 planner 的宽限期：一次性 CLI 的 turn 可能刚好结束，宿主唤醒需要时间；
    # 过了宽限期仍没有活着的 planner 才重选举（否则会抢在唤醒之前把 planner 清掉）。
    "planner_grace_seconds": 180,
    # 投票窗口对一次性 CLI 太短（实测 30s 内没人回来投票 → 0 票按 metrics 封盘）。
    # 投票期若还有参选者没投，就在 vote_max_seconds 内每 vote_poll_seconds 顺延一次。
    "vote_max_seconds": 300,
    "vote_poll_seconds": 30,
    # metrics 决胜的评分权重（配置页可调；封盘时随 result.scores 冻结）。
    "score_weights": dict(DEFAULT_SCORE_WEIGHTS),
}

PLATFORM_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")

# 投票理由最短长度：空理由等于没有审计价值（实测 3 张票理由全空）。
MIN_VOTE_REASON_CHARS = 4

# 同一个客户端的多种写法（控制台配置 id 用下划线，Agent 自报用连字符）。
CLIENT_ALIASES = {"claude_code": "claude-code"}


# ---------------------------------------------------------------------------
# 配置 / 项目字段
# ---------------------------------------------------------------------------


def normalize_score_weights(raw) -> dict:
    """Validate 0-50 per item; unknown keys dropped; all-zero falls back to defaults."""
    out = dict(DEFAULT_SCORE_WEIGHTS)
    if isinstance(raw, dict):
        for key in SCORE_WEIGHT_KEYS:
            if key not in raw:
                continue
            try:
                value = float(raw[key])
            except (TypeError, ValueError):
                continue
            if value != value:  # NaN
                continue
            out[key] = max(0.0, min(50.0, round(value, 3)))
    if sum(out.values()) <= 0:
        out = dict(DEFAULT_SCORE_WEIGHTS)
    return out


def policy(config: dict | None) -> dict:
    """Read defaults.election, merged over defaults; never mutate config."""
    raw = lib.config_get(config or {}, "defaults.election", {}) or {}
    if not isinstance(raw, dict):
        raw = {}
    out = dict(DEFAULT_POLICY)
    for key in DEFAULT_POLICY:
        if key in raw:
            out[key] = raw[key]
    try:
        out["campaign_window_seconds"] = max(0, min(900, int(out["campaign_window_seconds"])))
    except (TypeError, ValueError):
        out["campaign_window_seconds"] = DEFAULT_POLICY["campaign_window_seconds"]
    try:
        out["vote_window_seconds"] = max(0, min(300, int(out["vote_window_seconds"])))
    except (TypeError, ValueError):
        out["vote_window_seconds"] = DEFAULT_POLICY["vote_window_seconds"]
    try:
        out["max_rounds"] = max(1, min(5, int(out["max_rounds"])))
    except (TypeError, ValueError):
        out["max_rounds"] = DEFAULT_POLICY["max_rounds"]
    try:
        out["activity_window_seconds"] = max(30, min(3600, int(out["activity_window_seconds"])))
    except (TypeError, ValueError):
        out["activity_window_seconds"] = DEFAULT_POLICY["activity_window_seconds"]
    try:
        out["quorum_numerator"] = max(1, min(9, int(out["quorum_numerator"])))
        out["quorum_denominator"] = max(2, min(10, int(out["quorum_denominator"])))
        if out["quorum_numerator"] >= out["quorum_denominator"]:
            out["quorum_numerator"] = out["quorum_denominator"] - 1
    except (TypeError, ValueError, KeyError):
        out["quorum_numerator"] = DEFAULT_POLICY["quorum_numerator"]
        out["quorum_denominator"] = DEFAULT_POLICY["quorum_denominator"]
    try:
        out["campaign_max_seconds"] = max(60, min(7200, int(out["campaign_max_seconds"])))
    except (TypeError, ValueError):
        out["campaign_max_seconds"] = DEFAULT_POLICY["campaign_max_seconds"]
    try:
        out["quorum_poll_seconds"] = max(5, min(300, int(out["quorum_poll_seconds"])))
    except (TypeError, ValueError):
        out["quorum_poll_seconds"] = DEFAULT_POLICY["quorum_poll_seconds"]
    try:
        out["roster_ttl_seconds"] = max(60, min(21600, int(out["roster_ttl_seconds"])))
    except (TypeError, ValueError):
        out["roster_ttl_seconds"] = DEFAULT_POLICY["roster_ttl_seconds"]
    try:
        out["planner_grace_seconds"] = max(0, min(900, int(out["planner_grace_seconds"])))
    except (TypeError, ValueError):
        out["planner_grace_seconds"] = DEFAULT_POLICY["planner_grace_seconds"]
    try:
        out["vote_max_seconds"] = max(30, min(1800, int(out["vote_max_seconds"])))
    except (TypeError, ValueError):
        out["vote_max_seconds"] = DEFAULT_POLICY["vote_max_seconds"]
    try:
        out["vote_poll_seconds"] = max(5, min(300, int(out["vote_poll_seconds"])))
    except (TypeError, ValueError):
        out["vote_poll_seconds"] = DEFAULT_POLICY["vote_poll_seconds"]
    out["score_weights"] = normalize_score_weights(out.get("score_weights"))
    out["mode"] = str(out.get("mode") or "auto").lower()
    if out["mode"] not in ("auto", "on", "off"):
        out["mode"] = "auto"
    return out


def policy_for_project(config: dict | None, project: dict | None = None) -> dict:
    """Project policy.election if frozen, else config defaults.

    评分权重例外：老项目（policy 里没有 score_weights 字段）保留默认权重，
    不让「之后在配置页改权重」回溯改变历史项目的判定依据。
    """
    if isinstance(project, dict):
        frozen = (project.get("policy") or {}).get("election")
        if isinstance(frozen, dict) and frozen:
            merged = policy(config)
            merged.update({k: v for k, v in frozen.items() if k in DEFAULT_POLICY})
            if "score_weights" not in frozen:
                merged["score_weights"] = dict(DEFAULT_SCORE_WEIGHTS)
            return policy({"defaults": {"election": merged}})
    return policy(config)


def project_election(project: dict | None) -> dict:
    if not isinstance(project, dict):
        return {}
    value = project.get("election")
    return value if isinstance(value, dict) else {}


def phase(project: dict | None) -> str:
    value = project_election(project).get("phase")
    return value if value in PHASES else PHASE_NONE


def enabled(config: dict | None, project: dict | None = None) -> bool:
    override = (os.environ.get("AGENT_SWARM_ELECTION") or "").strip().lower()
    if override in ("0", "off", "false", "no"):
        return False
    if override in ("1", "on", "true", "yes"):
        pol = policy_for_project(config, project)
        return pol["mode"] != "off" and pol["campaign_window_seconds"] > 0
    pol = policy_for_project(config, project)
    if pol["mode"] == "off" or pol["campaign_window_seconds"] <= 0:
        return False
    return True


def _now(now=None):
    return now or lib.now_utc()


def _iso(dt) -> str:
    return lib.ts_str(dt)


def _epoch(value) -> int | None:
    if not value:
        return None
    try:
        return int(lib.parse_ts(value).timestamp())
    except (TypeError, ValueError):
        return None


def _read_project(pdir) -> dict:
    return lib.read_json(lib.project_json_path(pdir))


def _home_of(pdir) -> pathlib.Path:
    """项目目录 <home>/projects/<id> → <home>。"""
    return pathlib.Path(pdir).parent.parent


def _norm_goal(text) -> str:
    return " ".join(str(text or "").split()).strip()


def _goal_matches(project: dict, goal_text: str) -> bool:
    """分发记录里的 goal 与项目 goal 是否同一件事。

    project.name 是控制台目标按 80 字截断的副本，project.goal 是对象
    （statement/outcomes/… 可能被首个客户端细化过），所以既要比全等，
    也要允许「一个是另一个的前缀」。
    """
    goal_text = _norm_goal(goal_text)
    if not goal_text:
        return False
    candidates = []
    raw_goal = project.get("goal")
    if isinstance(raw_goal, str):
        candidates.append(raw_goal)
    elif isinstance(raw_goal, dict) and raw_goal.get("statement"):
        candidates.append(raw_goal.get("statement"))
    if project.get("name"):
        candidates.append(project.get("name"))
    for cand in candidates:
        cand = _norm_goal(cand)
        if not cand:
            continue
        if cand == goal_text:
            return True
        short, long_ = (cand, goal_text) if len(cand) <= len(goal_text) else (goal_text, cand)
        if len(short) >= 20 and long_.startswith(short):
            return True
    return False


def read_dispatch_roster(pdir, project: dict, pol: dict) -> list[str]:
    """本次分发勾了哪些客户端 —— 控制台写在 <home>/dispatch/latest.json。

    没有这份记录（例如手工在某个客户端里跑 /agent-swarm）就返回 []，
    退回按时间窗口封盘：没有「应到名单」就没有法定人数可言。
    """
    ttl = int(pol.get("roster_ttl_seconds") or DEFAULT_POLICY["roster_ttl_seconds"])
    path = _home_of(pdir) / "dispatch" / "latest.json"
    try:
        doc = lib.read_json(path)
    except (OSError, ValueError, lib.SwarmError):
        return []
    rows = doc.get("dispatches") if isinstance(doc, dict) else doc
    if not isinstance(rows, list):
        return []
    now_ts = int(lib.now_utc().timestamp())
    best, best_ts = [], -1
    for row in rows:
        if not isinstance(row, dict):
            continue
        if not _goal_matches(project, row.get("goal")):
            continue
        ts = _epoch(row.get("created_at") or row.get("ts"))
        if ts is None or now_ts - ts > ttl:
            continue
        clients = sorted({canonical_client(item) for item in (row.get("clients") or []) if item})
        # 派发失败的客户端不该还能拉高法定人数：控制台把失败写进 row.failed，
        # 这里从应到名单里剔除（实测 7 个里 2 个 prepare 失败，quorum=5 天然凑不齐）。
        failed = {canonical_client(item) for item in (row.get("failed") or []) if item}
        if failed:
            clients = [item for item in clients if item not in failed]
        if clients and ts > best_ts:
            best, best_ts = clients, ts
    return best


def quorum_for(count: int, pol: dict) -> int:
    """「严格大于 num/den」→ floor(num*n/den)+1。

    3 个应到时要求 3 个全到（严格大于 2/3 的 2）；5 个时要求 4 个。
    """
    if count <= 0:
        return 0
    den = max(2, int(pol.get("quorum_denominator") or DEFAULT_POLICY["quorum_denominator"]))
    num = int(pol.get("quorum_numerator") or DEFAULT_POLICY["quorum_numerator"])
    num = max(1, min(num, den - 1))
    return (num * count) // den + 1


def canonical_client(value) -> str:
    """把同一个客户端的多种写法归一，且不把陌生名字塌缩成 "other"。

    实测两个坑：① 控制台配置用 ``claude_code``（下划线），Agent 自报 ``claude-code``；
    ② ``agy`` 当时不在 lib.CLIENTS 里，``lib.normalize_client`` 会把它变成 ``other``，
    于是「应到 7」里混进一个假客户端、真正的人反而被算漏。法定人数依赖这份名单，
    所以这里必须精确：已知别名归一，未知名字保留原名。
    """
    raw = str(value or "").strip().lower()
    if not raw:
        return "unknown"
    raw = CLIENT_ALIASES.get(raw, raw)
    if raw in lib.CLIENTS:
        return raw
    cleaned = re.sub(r"[^a-z0-9._-]+", "-", raw).strip("-._")
    return (cleaned or "unknown")[:64]


def joined_clients(pdir) -> list[str]:
    """已入群的客户端（coordinator 角色，按 client 去重，不看到场时长）。"""
    seen = set()
    for agent in _agents(pdir):
        if lib.agent_role(agent) != "coordinator":
            continue
        client = canonical_client(agent.get("client"))
        if client:
            seen.add(client)
    return sorted(seen)


def _write_project(pdir, project: dict) -> dict:
    expected = project.get("version")
    project["version"] = int(expected or 0) + 1
    project["updated_at"] = lib.ts_str()
    written = lib.write_json_versioned(lib.project_json_path(pdir), project, expected)
    return written


def _release_plan_lease_locked(pdir) -> bool:
    """Unlink plan.lease while the caller already holds the project lock."""
    path = pathlib.Path(pdir) / "board" / "plan.lease.json"
    if path.is_file():
        try:
            path.unlink()
            return True
        except OSError:
            return False
    return False


def _project_lock(pdir, config):
    return lib.lock(
        pdir, "project",
        timeout=lib.lock_timeout_of(config),
        stale_seconds=lib.stale_lock_of(config),
    )


def _emit(pdir, project, agent, client, session, event_type, summary, details=None, config=None):
    try:
        return lib.emit_event(pdir, project.get("project_id"), agent, client,
                              session, event_type, summary, details=details,
                              config=config)
    except lib.SwarmError:
        # Election events must never make an enter/claim fail; append_event
        # validates against the schema, so an old copy without the new enum
        # gracefully degrades to no event.
        return None


def safe_client(client: str | None) -> str:
    value = lib.normalize_client(client or "unknown")
    value = re.sub(r"[^a-z0-9._-]+", "-", value.lower()).strip("-._")
    if not value:
        value = "unknown"
    return value[:64]


def platform_id_for(project: dict, client: str) -> str:
    # 用规范 client：claude_code / claude-code 必须落到同一个 platform 文件，
    # 否则同一客户端会变成两个「参选者」（实测 tally 里出现 claude-code 与 claude_code 两份）。
    value = canonical_client(client)
    if not PLATFORM_ID_RE.match(value):
        value = "c-" + hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]
    return value


# ---------------------------------------------------------------------------
# 路径 / 读写
# ---------------------------------------------------------------------------


def election_root(pdir):
    return pathlib.Path(pdir) / "board" / "election"


def round_dir(pdir, round_no: int):
    return election_root(pdir) / str(int(round_no))


def election_path(pdir, round_no: int):
    return round_dir(pdir, round_no) / "election.json"


def platform_dir(pdir, round_no: int):
    return round_dir(pdir, round_no) / "platforms"


def platform_path(pdir, round_no: int, project: dict, client: str):
    return platform_dir(pdir, round_no) / ("platform-%s.json" % platform_id_for(project, client))


def ballots_dir(pdir, round_no: int):
    return round_dir(pdir, round_no) / "ballots"


def ballot_path(pdir, round_no: int, client: str):
    return ballots_dir(pdir, round_no) / ("ballot-%s.json" % canonical_client(client))


def result_path(pdir, round_no: int):
    return round_dir(pdir, round_no) / "result.json"


def read_election(pdir, round_no: int = None):
    if round_no is None:
        root = election_root(pdir)
        if not root.is_dir():
            return None
        rounds = []
        for child in root.iterdir():
            if child.is_dir() and child.name.isdigit():
                rounds.append(int(child.name))
        if not rounds:
            return None
        round_no = max(rounds)
    path = election_path(pdir, round_no)
    if not path.is_file():
        return None
    return lib.read_json(path)


def read_result(pdir, round_no: int):
    path = result_path(pdir, round_no)
    if not path.is_file():
        return None
    return lib.read_json(path)


def read_platforms(pdir, round_no: int) -> list[dict]:
    directory = platform_dir(pdir, round_no)
    if not directory.is_dir():
        return []
    out = []
    for path in sorted(directory.glob("platform-*.json")):
        try:
            doc = lib.read_json(path)
        except (OSError, ValueError, lib.SwarmError):
            continue
        if isinstance(doc, dict):
            out.append(doc)
    return out


def read_ballots(pdir, round_no: int) -> list[dict]:
    directory = ballots_dir(pdir, round_no)
    if not directory.is_dir():
        return []
    out = []
    for path in sorted(directory.glob("ballot-*.json")):
        try:
            doc = lib.read_json(path)
        except (OSError, ValueError, lib.SwarmError):
            continue
        if isinstance(doc, dict):
            out.append(doc)
    return out


def _hash_docs(docs: list[dict]) -> str:
    payload = json.dumps(sorted(docs, key=lambda d: json.dumps(d, sort_keys=True)),
                         ensure_ascii=False, sort_keys=True).encode("utf-8")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def platforms_digest(pdir, round_no: int) -> str:
    return _hash_docs(read_platforms(pdir, round_no))


def ballots_digest(pdir, round_no: int) -> str:
    return _hash_docs(read_ballots(pdir, round_no))


# ---------------------------------------------------------------------------
# 平台（竞选纲领）
# ---------------------------------------------------------------------------


def _validate_platform(doc: dict) -> None:
    errors = lib.validate_doc("platform", doc)
    if errors:
        raise lib.SwarmError(
            "SCHEMA_INVALID",
            "platform does not match schemas/platform.schema.json: %s"
            % "; ".join(errors[:6]),
            lib.EXIT_USAGE, {"errors": errors})


def _valid_platform_docs(pdir, round_no: int, project: dict) -> list[dict]:
    out = []
    for doc in read_platforms(pdir, round_no):
        if doc.get("round") != round_no:
            continue
        author = doc.get("author_agent")
        client = lib.normalize_client(doc.get("author_client") or "")
        agent = lib.read_agent(pdir, author) if author else None
        if agent is None or lib.agent_role(agent) != "coordinator":
            continue
        if lib.normalize_client(agent.get("client")) != client:
            continue
        out.append(doc)
    return out


def submit_platform(pdir, project: dict, agent: str, client: str, session_id: str,
                    platform: dict, config: dict) -> dict:
    """Write/update the author's platform during CAMPAIGN."""
    with _project_lock(pdir, config):
        fresh = _read_project(pdir)
        if fresh.get("status") != "active":
            raise lib.SwarmError("PROJECT_NOT_ACTIVE",
                                 "project is %s" % fresh.get("status"),
                                 lib.EXIT_NOT_FOUND)
        election = read_election(pdir)
        if not election:
            raise lib.SwarmError("ELECTION_NOT_OPEN", "no election is open",
                                 lib.EXIT_NOT_FOUND)
        if election.get("phase") != PHASE_CAMPAIGN:
            raise lib.SwarmError("ELECTION_IN_PROGRESS",
                                 "election phase is %s; platforms are frozen"
                                 % election.get("phase"), lib.EXIT_CONFLICT)
        deadline = _epoch(election.get("campaign_deadline"))
        now = int(_now().timestamp())
        if deadline is not None and now > deadline:
            raise lib.SwarmError("ELECTION_IN_PROGRESS",
                                 "campaign deadline passed; platform is frozen",
                                 lib.EXIT_CONFLICT)
        agent_doc = lib.read_agent(pdir, agent)
        if agent_doc is None:
            raise lib.SwarmError("AGENT_NOT_FOUND", "agent %s is not registered" % agent,
                                 lib.EXIT_NOT_FOUND)
        if lib.agent_role(agent_doc) != "coordinator":
            raise lib.SwarmError("ELECTION_NOT_ELIGIBLE",
                                 "only a coordinator may submit a platform",
                                 lib.EXIT_USAGE)
        normalized = safe_client(client)
        if lib.normalize_client(agent_doc.get("client")) != normalized:
            raise lib.SwarmError("ELECTION_NOT_ELIGIBLE",
                                 "agent client does not match platform client",
                                 lib.EXIT_USAGE)
        doc = dict(platform or {})
        doc.update({
            "platform_id": platform_id_for(fresh, normalized),
            "round": int(election.get("round") or 1),
            "author_agent": agent,
            "author_client": normalized,
            "updated_at": lib.ts_str(),
        })
        doc.setdefault("version", 1)
        _validate_platform(doc)
        directory = platform_dir(pdir, doc["round"])
        directory.mkdir(parents=True, exist_ok=True)
        path = platform_path(pdir, doc["round"], fresh, normalized)
        existing = None
        if path.is_file():
            try:
                existing = lib.read_json(path)
            except (OSError, ValueError, lib.SwarmError):
                existing = None
        if existing is not None:
            if safe_client(existing.get("author_client")) != normalized:
                raise lib.SwarmError("ELECTION_NOT_ELIGIBLE",
                                     "platform belongs to another client",
                                     lib.EXIT_USAGE)
            doc["version"] = int(existing.get("version") or 0) + 1
            written = lib.write_json_versioned(path, doc, existing.get("version"))
        else:
            lib.create_json_exclusive(path, doc)
            written = doc
        _emit(pdir, fresh, agent, normalized, session_id,
              "election.platform_submitted",
              "platform submitted by %s (round %s)" % (normalized, doc["round"]),
              details={"round": doc["round"], "platform_id": doc["platform_id"]},
              config=config)
        return written


# ---------------------------------------------------------------------------
# 投票 / 计票 / 封盘
# ---------------------------------------------------------------------------


SCORE_LABELS = [
    ("outcomes", "目标 outcomes"),
    ("acceptance", "验收标准"),
    ("task_count", "任务草案数量"),
    ("atomic", "任务原子性"),
    ("deps", "无阻塞依赖"),
    ("risks", "风险与对策"),
    ("rationale", "参选理由"),
]


def score_breakdown(doc: dict, weights: dict | None = None) -> dict:
    """平台评分的分项明细（确定性、可复算）。

    面板「评分明细」直接用它，_score_platform 的总分也由它求和 —— 只有一份算法，
    不会出现「面板 87.5 但实际按 82 决胜」的分歧。weights 来自 project policy，
    控制台配置页可调（默认见 DEFAULT_SCORE_WEIGHTS）。
    """
    weight = normalize_score_weights(weights)
    goal = doc.get("goal_refinement") if isinstance(doc.get("goal_refinement"), dict) else {}
    outcomes = [x for x in (goal.get("outcomes") or []) if str(x).strip()]
    acceptance = [x for x in (goal.get("acceptance_criteria") or []) if str(x).strip()]
    tasks = [t for t in (doc.get("tasks") or []) if isinstance(t, dict)]
    atomic = 0
    for task in tasks:
        outputs = task.get("outputs") or []
        acc = task.get("acceptance_criteria") or []
        objective = str(task.get("objective") or "")
        if len(outputs) <= 4 and len(acc) <= 6 and len(objective) <= 400:
            atomic += 1
    deps = [d for t in tasks for d in (t.get("dependencies") or [])]
    risks = [r for r in (goal.get("risks") or [])
             if isinstance(r, dict) and r.get("mitigation")]
    parts = {
        "outcomes": weight["outcomes"] if outcomes else 0.0,
        "acceptance": weight["acceptance"] if acceptance else 0.0,
        # 任务数量：按权重等比缩放（默认权重 10 时每任务 1.5 分）
        "task_count": min(weight["task_count"],
                          len(tasks) * (weight["task_count"] / 10.0) * 1.5),
        "atomic": weight["atomic"] * (atomic / len(tasks) if tasks else 0.0),
        # 无依赖给满，有依赖给 2/3（与默认 15/10 的 2/3 比例一致）
        "deps": weight["deps"] if tasks and not deps else (
            round(weight["deps"] * 2.0 / 3.0, 3) if tasks else 0.0),
        "risks": weight["risks"] if risks else 0.0,
        "rationale": weight["rationale"] if doc.get("rationale") else 0.0,
    }
    total = round(min(100.0, sum(parts.values())), 3)
    return {
        "total": total,
        "parts": [{"key": key, "label": label, "max": weight[key],
                   "points": round(parts[key], 3)}
                  for key, label in SCORE_LABELS],
        "facts": {"tasks": len(tasks), "atomic_tasks": atomic,
                  "dependencies": len(deps), "outcomes": len(outcomes),
                  "acceptance": len(acceptance), "risks": len(risks)},
        "weights": dict(weight),
    }


def _score_platform(doc: dict, weights: dict | None = None) -> float:
    """确定性评分（平票/metrics 决胜用）；weights 来自 project policy。"""
    return score_breakdown(doc, weights)["total"]


def _platform_newer(left: dict, right: dict) -> bool:
    """比较两份 platform 的新旧（version 优先，其次 updated_at）。"""
    lv = int(left.get("version") or 0)
    rv = int(right.get("version") or 0)
    if lv != rv:
        return lv > rv
    return str(left.get("updated_at") or "") >= str(right.get("updated_at") or "")


def _candidate_map(pdir, round_no: int, project: dict) -> dict[str, dict]:
    """参选者：按**规范 client** 归并，同一客户端的重复 platform 保留较新的一份。"""
    out = {}
    for doc in _valid_platform_docs(pdir, round_no, project):
        cid = canonical_client(doc.get("author_client"))
        previous = out.get(cid)
        if previous is None or _platform_newer(doc, previous):
            out[cid] = doc
    return out


def _valid_ballots(pdir, round_no: int, candidates: dict[str, dict],
                   election: dict) -> list[dict]:
    deadline = _epoch(election.get("vote_deadline"))
    out = []
    for ballot in read_ballots(pdir, round_no):
        if ballot.get("round") != round_no:
            continue
        voter = canonical_client(ballot.get("voter_client"))
        if voter not in candidates:
            continue
        target = canonical_client(ballot.get("voted_for"))
        if target not in candidates:
            continue
        agent = lib.read_agent(pdir, ballot.get("voter_agent") or "")
        if agent is None or lib.agent_role(agent) != "coordinator":
            continue
        if canonical_client(agent.get("client")) != voter:
            continue
        voted = _epoch(ballot.get("voted_at"))
        if deadline is not None and (voted is None or voted > deadline):
            continue
        out.append(ballot)
    # one ballot per canonical client: keep the earliest voted_at (tie: lexicographic agent)
    best = {}
    for ballot in out:
        voter = canonical_client(ballot.get("voter_client"))
        key = (_epoch(ballot.get("voted_at")) or 0, ballot.get("voted_at") or "")
        if voter not in best or key < best[voter][0]:
            best[voter] = (key, ballot)
    return [item[1] for item in best.values()]


def cast_ballot(pdir, project: dict, agent: str, client: str, session_id: str,
                voted_for: str, reason: str, config: dict) -> dict:
    with _project_lock(pdir, config):
        fresh = _read_project(pdir)
        election = read_election(pdir)
        if not election:
            raise lib.SwarmError("ELECTION_NOT_OPEN", "no election is open",
                                 lib.EXIT_NOT_FOUND)
        if election.get("phase") != PHASE_VOTE:
            raise lib.SwarmError("ELECTION_IN_PROGRESS",
                                 "voting is only allowed in phase %s" % PHASE_VOTE,
                                 lib.EXIT_CONFLICT)
        deadline = _epoch(election.get("vote_deadline"))
        if deadline is not None and int(_now().timestamp()) > deadline:
            raise lib.SwarmError("ELECTION_IN_PROGRESS", "vote deadline passed",
                                 lib.EXIT_CONFLICT)
        round_no = int(election.get("round") or 1)
        candidates = _candidate_map(pdir, round_no, fresh)
        voter = safe_client(client)
        agent_doc = lib.read_agent(pdir, agent)
        if agent_doc is None or lib.agent_role(agent_doc) != "coordinator":
            raise lib.SwarmError("ELECTION_NOT_ELIGIBLE",
                                 "only a registered coordinator may vote",
                                 lib.EXIT_USAGE)
        if canonical_client(agent_doc.get("client")) != voter:
            raise lib.SwarmError("ELECTION_NOT_ELIGIBLE",
                                 "agent client does not match voter_client",
                                 lib.EXIT_USAGE)
        if voter not in candidates:
            raise lib.SwarmError("ELECTION_NOT_ELIGIBLE",
                                 "client %s did not submit a platform" % voter,
                                 lib.EXIT_USAGE)
        target = canonical_client(voted_for)
        if target not in candidates:
            raise lib.SwarmError("ELECTION_NOT_ELIGIBLE",
                                 "voted_for %s is not a valid platform" % target,
                                 lib.EXIT_USAGE)
        # 投票理由必须写明（实测 3 张票理由全空，面板「理由」列全空，审计没法用）。
        reason = str(reason or "").strip()[:100]
        if len(reason) < MIN_VOTE_REASON_CHARS:
            raise lib.SwarmError(
                "USAGE",
                "vote requires --reason with at least %d characters (why this candidate)"
                % MIN_VOTE_REASON_CHARS,
                lib.EXIT_USAGE)
        ballot = {
            "round": round_no,
            "voter_client": voter,
            "voter_agent": agent,
            "voted_for": target,
            "reason": reason,
            "voted_at": lib.ts_str(),
        }
        path = ballot_path(pdir, round_no, voter)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file():
            raise lib.SwarmError("ELECTION_NOT_ELIGIBLE",
                                 "client %s has already voted" % voter,
                                 lib.EXIT_CONFLICT)
        lib.create_json_exclusive(path, ballot)
        _emit(pdir, fresh, agent, voter, session_id, "election.vote_cast",
              "vote cast by %s (round %s)" % (voter, round_no),
              details={"round": round_no, "voter_client": voter,
                       "voted_for": target}, config=config)
        return ballot


def _select_winner(pdir, round_no: int, project: dict, election: dict,
                   weights: dict | None = None):
    candidates = _candidate_map(pdir, round_no, project)
    ballots = _valid_ballots(pdir, round_no, candidates, election)
    tally = {cid: 0 for cid in candidates}
    for ballot in ballots:
        tally[safe_client(ballot.get("voted_for"))] = tally.get(
            safe_client(ballot.get("voted_for")), 0) + 1
    if not candidates:
        return None, tally, ballots, "fallback"
    best_votes = max(tally.values()) if tally else 0
    if len(candidates) == 1:
        winner = next(iter(candidates))
        # 只有一个候选 → 没发生竞选。不再谎称 acclamation「当选」。
        return candidates[winner], tally, ballots, "single_client"
    if best_votes == 0:
        scored = sorted(
            candidates.items(),
            key=lambda item: (-_score_platform(item[1], weights), item[0]))
        return candidates[scored[0][0]], tally, ballots, "metrics"
    top = [cid for cid, count in tally.items() if count == best_votes]
    if len(top) == 1:
        return candidates[top[0]], tally, ballots, "plurality"
    top.sort(key=lambda cid: (-_score_platform(candidates[cid], weights), cid))
    return candidates[top[0]], tally, ballots, "metrics"


def _update_project_election(project: dict, election: dict) -> dict:
    state = {
        "mode": (project.get("policy") or {}).get("election", {}).get("mode", "on"),
        "phase": election.get("phase"),
        "round": election.get("round"),
        "campaign_deadline": election.get("campaign_deadline"),
        "vote_deadline": election.get("vote_deadline"),
        "result_digest": election.get("result_digest"),
        "sealed_at": election.get("sealed_at"),
        "opened_at": election.get("opened_at"),
    }
    project["election"] = {key: value for key, value in state.items()
                           if value is not None}
    return project


def _fallback_planner(pdir, project: dict, config: dict, now=None) -> tuple[str | None, str | None]:
    created_by = project.get("created_by")
    if created_by and _agent_active(pdir, created_by, config, now):
        agent = lib.read_agent(pdir, created_by)
        if agent is not None and lib.agent_role(agent) == "coordinator":
            return created_by, lib.normalize_client(agent.get("client"))
    for agent, client in _active_coordinators(pdir, config, now):
        return agent, client
    if created_by:
        agent = lib.read_agent(pdir, created_by)
        if agent is not None:
            return created_by, lib.normalize_client(agent.get("client"))
    return None, None


def _planner_client_active(pdir, project: dict, config: dict, now=None) -> bool:
    """A live coordinator of the planner client is required for integration."""
    client_id = safe_client(project.get("planner_client") or "")
    if not client_id:
        return False
    now_ts = int((now or lib.now_utc()).timestamp())
    window = int(policy_for_project(config, project)["activity_window_seconds"])
    for agent in _agents(pdir):
        if safe_client(agent.get("client")) != client_id:
            continue
        if lib.agent_role(agent) != "coordinator":
            continue
        last = _epoch(agent.get("last_seen"))
        if last is not None and last >= now_ts - window:
            return True
    return False


def _copy_platforms_to_round(pdir, old_round: int, new_round: int, project: dict,
                             now_iso: str) -> int:
    copied = 0
    for doc in read_platforms(pdir, old_round):
        inherited = dict(doc)
        inherited["round"] = new_round
        inherited["version"] = 1
        inherited["updated_at"] = now_iso
        path = platform_path(pdir, new_round, project,
                             inherited.get("author_client") or "")
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.is_file():
            lib.create_json_exclusive(path, inherited)
            copied += 1
    return copied


def _reelect_locked(pdir, project: dict, agent: str, client: str, session_id: str,
                    config: dict, now=None) -> dict:
    """Start round+1, inheriting platforms, after the planner client went stale."""
    old = read_election(pdir) or {}
    if old.get("fallback"):
        return old
    old_round = int(old.get("round") or 1)
    pol = policy_for_project(config, project)
    max_rounds = int(pol["max_rounds"])
    now_dt = now or lib.now_utc()
    now_iso = _iso(now_dt)
    fresh = _read_project(pdir)
    if old_round >= max_rounds:
        # Give up on election; hand planning to a live coordinator/created_by.
        fallback_agent, fallback_client = _fallback_planner(
            pdir, fresh, config, now_dt)
        if not fallback_agent:
            raise lib.SwarmError(
                "ELECTION_EXHAUSTED",
                "election exceeded %d rounds and no active fallback planner exists"
                % max_rounds, lib.EXIT_POLICY, {"round": old_round})
        token = secrets.token_hex(8)
        fresh.update({
            "planner": fallback_agent,
            "planner_client": fallback_client,
            "planner_round": old_round,
            "planner_token": token,
            "planner_elected_at": now_iso,
            "closure_owner": fallback_agent,
            "closure_client": fallback_client,
            "plan_sources": [],
        })
        old["phase"] = PHASE_INTEGRATING
        old["fallback"] = True
        old["sealed_at"] = now_iso
        old["version"] = int(old.get("version") or 0) + 1
        lib.write_json_versioned(election_path(pdir, old_round), old,
                                 int(old.get("version") or 1) - 1)
        _update_project_election(fresh, old)
        _write_project(pdir, fresh)
        _release_plan_lease_locked(pdir)
        _emit(pdir, fresh, agent, client, session_id, "election.fallback",
              "election exhausted; fallback planner %s" % fallback_client,
              details={"round": old_round, "planner": fallback_agent},
              config=config)
        return old
    new_round = old_round + 1
    copied = _copy_platforms_to_round(pdir, old_round, new_round, fresh, now_iso)
    election = {
        "round": new_round,
        "phase": PHASE_CAMPAIGN,
        "opened_by": agent,
        "opened_client": safe_client(client),
        "opened_at": now_iso,
        "campaign_deadline": lib.ts_add(
            now_iso, int(pol["campaign_window_seconds"])),
        "vote_deadline": lib.ts_add(
            now_iso, int(pol["campaign_window_seconds"]) + int(pol["vote_window_seconds"])),
        "policy": pol,
        "inherited_from": old_round,
        "inherited_platforms": copied,
        "version": 1,
    }
    # 应到名单/法定人数必须跟着继承到新一轮：否则重选举轮就退回「先到先封盘」，
    # 实测踩到（第 2 轮 election.json 没有 expected_clients/quorum）。
    inherited_expected = [canonical_client(item) for item in (old.get("expected_clients") or [])]
    if not inherited_expected:
        inherited_expected = read_dispatch_roster(pdir, fresh, pol)
    if len(inherited_expected) >= 2:
        election["expected_clients"] = inherited_expected
        election["quorum"] = quorum_for(len(inherited_expected), pol)
    path = election_path(pdir, new_round)
    path.parent.mkdir(parents=True, exist_ok=True)
    lib.create_json_exclusive(path, election)
    for key in ("planner", "planner_client", "planner_round", "planner_token",
                "planner_elected_at"):
        fresh.pop(key, None)
    fresh["plan_sources"] = []
    fallback_agent, fallback_client = _fallback_planner(pdir, fresh, config, now_dt)
    if fallback_agent:
        fresh["closure_owner"] = fallback_agent
        fresh["closure_client"] = fallback_client
    _update_project_election(fresh, election)
    _write_project(pdir, fresh)
    _release_plan_lease_locked(pdir)
    _emit(pdir, fresh, agent, client, session_id, "election.reelected",
          "planner client stale; starting election round %d" % new_round,
          details={"round": new_round, "inherited_from": old_round,
                   "platforms": copied}, config=config)
    _emit(pdir, fresh, agent, client, session_id, "planner.transferred",
          "planning transferred to election round %d" % new_round,
          details={"from_round": old_round, "to_round": new_round},
          config=config)
    return election


def _transfer_closure_locked(pdir, project: dict, agent: str, client: str,
                            session_id: str, config: dict, now=None) -> dict:
    """After integration, if closure_owner is stale, move it without replanning."""
    fresh = _read_project(pdir)
    if phase(fresh) != PHASE_EXECUTION:
        return fresh
    current = fresh.get("closure_owner")
    if current and _agent_active(pdir, current, config, now):
        return fresh
    fallback_agent, fallback_client = _fallback_planner(pdir, fresh, config, now)
    if not fallback_agent:
        return fresh
    fresh["closure_owner"] = fallback_agent
    fresh["closure_client"] = fallback_client
    _write_project(pdir, fresh)
    _emit(pdir, fresh, agent, client, session_id, "closure.transferred",
          "closure owner transferred to %s" % fallback_client,
          details={"closure_owner": fallback_agent,
                   "closure_client": fallback_client}, config=config)
    return fresh



def _seal_locked(pdir, project: dict, agent: str, client: str, session_id: str,
                 config: dict, now=None) -> dict:
    election = read_election(pdir)
    round_no = int(election.get("round") or 1)
    # 评分权重来自 project policy（控制台配置页可调，创建项目时冻结）
    weights = policy_for_project(config, project).get("score_weights")
    winner_platform, tally, ballots, method = _select_winner(
        pdir, round_no, project, election, weights)
    platforms = read_platforms(pdir, round_no)
    # 评分明细随结果冻结：metrics 决胜/平票决胜时，面板要能解释「凭什么是它」，
    # 而不是只显示 method=metrics。与 _score_platform 同一份实现，可复算。
    score_detail = {}
    for doc in platforms:
        cid = canonical_client(doc.get("author_client"))
        detail = score_breakdown(doc, weights)
        score_detail[cid] = {"total": detail["total"],
                             "parts": detail["parts"],
                             "facts": detail["facts"],
                             "weights": detail["weights"]}
    pdigest = _hash_docs(platforms)
    bdigest = _hash_docs(ballots)
    now_iso = lib.ts_str(now)
    if winner_platform is None:
        winner_agent, winner_client = _fallback_planner(pdir, project, config, now)
        if not winner_agent:
            raise lib.SwarmError("ELECTION_EXHAUSTED",
                                 "no candidate and no fallback planner",
                                 lib.EXIT_POLICY)
        method = "fallback"
        winner_platform_id = None
    else:
        winner_agent = winner_platform.get("author_agent")
        winner_client = safe_client(winner_platform.get("author_client"))
        winner_platform_id = winner_platform.get("platform_id")
        winner_agent_doc = lib.read_agent(pdir, winner_agent)
        if winner_agent_doc is None or lib.agent_role(winner_agent_doc) != "coordinator":
            winner_agent, winner_client = _fallback_planner(pdir, project, config, now)
            method = "fallback"
            winner_platform_id = None
    token = secrets.token_hex(8)
    election_doc = read_election(pdir) or {}
    quorum = int(election_doc.get("quorum") or 0)
    expected_clients = list(election_doc.get("expected_clients") or [])
    joined = joined_clients(pdir)
    # 人没到齐也封盘（正常路径已被法定人数闸挡住，这里只是兜底）时必须说实话：
    # 用 quorum_short 标注，而不是伪装成正常选举结果。
    if quorum and len(platforms) < quorum and method != "fallback":
        method = "quorum_short"
    result = {
        "round": round_no,
        "winner_client": winner_client,
        "winner_agent": winner_agent,
        "winner_platform_id": winner_platform_id,
        "tally": tally,
        "method": method,
        "platforms_digest": pdigest,
        "ballots_digest": bdigest,
        "sealed_at": now_iso,
        "sealed_by": agent,
        "synthesis_required": bool(winner_platform_id),
        "scores": score_detail,
    }
    path = result_path(pdir, round_no)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        existing = read_result(pdir, round_no)
        if isinstance(existing, dict):
            result = existing
    else:
        try:
            lib.create_json_exclusive(path, result)
        except FileExistsError:
            existing = read_result(pdir, round_no)
            if isinstance(existing, dict):
                result = existing
    fresh = _read_project(pdir)
    result_digest = "sha256:" + hashlib.sha256(
        json.dumps(result, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    election = read_election(pdir) or {}
    if election:
        election["phase"] = PHASE_INTEGRATING
        election["result_digest"] = result_digest
        election["sealed_at"] = now_iso
        expected = int(election.get("version") or 0)
        election["version"] = expected + 1
        lib.write_json_versioned(election_path(pdir, round_no), election, expected)
    fresh.update({
        "planner": winner_agent,
        "planner_client": winner_client,
        "planner_round": round_no,
        "planner_token": token,
        "planner_elected_at": now_iso,
        "closure_owner": winner_agent,
        "closure_client": winner_client,
        "plan_sources": [],
        "election": dict(project_election(fresh)),
    })
    fresh["election"].update({
        "phase": PHASE_INTEGRATING,
        "round": round_no,
        "result_digest": result_digest,
        "sealed_at": now_iso,
    })
    _update_project_election(fresh, fresh["election"])
    _write_project(pdir, fresh)
    event_type = "election.sealed"
    if method == "acclamation":
        event_type = "election.acclaimed"
    elif method in ("single_client", "quorum_short"):
        # 单候选 / 人数不够：事件名就说「没竞选」，面板据此显示「未发生竞选」。
        event_type = "election.skipped"
    elif method == "fallback":
        event_type = "election.fallback"
    _emit(pdir, fresh, agent, client, session_id, event_type,
          "election sealed: planner=%s (%s)" % (winner_client, method),
          details={"round": round_no, "winner_client": winner_client,
                   "winner_agent": winner_agent, "method": method,
                   "tally": tally, "platforms_digest": pdigest,
                   "ballots_digest": bdigest,
                   "quorum": quorum or None,
                   "joined_clients": joined,
                   "expected_clients": expected_clients or None}, config=config)
    return result


def _abort_planner_unavailable(pdir, project: dict, agent: str, client: str,
                               session_id: str, config: dict, now) -> dict:
    """integrating 阶段重选次数用尽仍没有活的 planner：终止项目，别无限重试。"""
    election = read_election(pdir)
    if not election:
        return {}
    now_iso = _iso(_now(now))
    election["phase"] = PHASE_ABORTED
    election["aborted_at"] = now_iso
    election["abort_reason"] = "PLANNER_UNAVAILABLE"
    version = int(election.get("version") or 0)
    election["version"] = version + 1
    lib.write_json_versioned(election_path(pdir, election.get("round")), election, version)
    fresh = _read_project(pdir)
    reason = ("planner unavailable: round %s planner %s never came back after %ss; "
              "project paused instead of looping re-elections"
              % (election.get("round"), fresh.get("planner_client") or "-",
                 election.get("sealed_at") or "?"))
    fresh["status"] = "paused"
    fresh["paused_reason"] = reason
    _update_project_election(fresh, election)
    _write_project(pdir, fresh)
    _emit(pdir, fresh, agent, client, session_id, "election.quorum_failed",
          reason,
          details={"round": election.get("round"),
                   "reason": "PLANNER_UNAVAILABLE",
                   "planner_client": fresh.get("planner_client")},
          config=config)
    return election


def _hold_for_quorum(pdir, project: dict, election: dict, agent: str, client: str,
                     session_id: str, config: dict, now, candidates: list[str],
                     joined: list[str], quorum: int) -> str:
    """参选者不足法定人数：返回 "wait"（顺延等待）或 "abort"（等到上限仍不足）。

    法定人数算的是**参选者**（提交了 platform 的人），不是「入群了但没交方案」的人。
    超过 campaign_max_seconds（默认 900s = 15 分钟）还没到 >2/3：**终止项目**，
    不降级封盘 —— 没有参选方案的一次输入分发，不是竞选。
    """
    pol = policy_for_project(config, project)
    now_dt = _now(now)
    now_ts = int(now_dt.timestamp())
    opened = _epoch(election.get("opened_at")) or now_ts
    hard = opened + int(pol["campaign_max_seconds"])
    if now_ts >= hard:
        return "abort"
    step = int(pol["quorum_poll_seconds"])
    until = min(hard, now_ts + step)
    campaign_deadline = lib.ts_add(lib.ts_str(now_dt), until - now_ts)
    vote_deadline = lib.ts_add(campaign_deadline, int(pol["vote_window_seconds"]))
    expected = [canonical_client(item) for item in (election.get("expected_clients") or [])]
    # 派发还在进行：失败/跳过的客户端会陆续写进 roster.failed，法定人数跟着收缩，
    # 否则一个 prepare 失败的客户端会让 quorum 永远够不到。
    refreshed = read_dispatch_roster(pdir, project, pol)
    if refreshed and sorted(refreshed) != sorted(expected):
        expected = refreshed
        new_quorum = quorum_for(len(expected), pol)
        election["expected_clients"] = expected
        if new_quorum:
            election["quorum"] = new_quorum
            quorum = new_quorum
    missing = [item for item in expected if item not in candidates]
    election["campaign_deadline"] = campaign_deadline
    election["vote_deadline"] = vote_deadline
    election["extensions"] = int(election.get("extensions") or 0) + 1
    version = int(election.get("version") or 0)
    election["version"] = version + 1
    lib.write_json_versioned(election_path(pdir, election.get("round")), election, version)
    fresh = _read_project(pdir)
    _update_project_election(fresh, election)
    _write_project(pdir, fresh)
    _emit(pdir, fresh, agent, client, session_id, "election.waiting",
          "quorum not reached (%d/%d candidates submitted, need %d); "
          "campaign extended until %s" % (len(candidates), len(expected), quorum,
                                          campaign_deadline),
          details={"round": election.get("round"), "quorum": quorum,
                   "expected_clients": expected, "candidates": candidates,
                   "joined_clients": joined,
                   "missing_candidates": missing,
                   "campaign_deadline": campaign_deadline}, config=config)
    return "wait"


def _abort_quorum(pdir, project: dict, election: dict, agent: str, client: str,
                  session_id: str, config: dict, now, candidates: list[str],
                  joined: list[str], quorum: int) -> dict:
    """等待超时仍不足 >2/3 参选者：终止项目并把原因写清楚（不伪装成选举结果）。"""
    now_dt = _now(now)
    now_iso = lib.ts_str(now_dt)
    opened = _epoch(election.get("opened_at")) or int(now_dt.timestamp())
    waited = max(0, int(now_dt.timestamp()) - opened)
    expected = [canonical_client(item) for item in (election.get("expected_clients") or [])]
    missing = [item for item in expected if item not in candidates]
    election["phase"] = PHASE_ABORTED
    election["aborted_at"] = now_iso
    election["abort_reason"] = "QUORUM_NOT_REACHED"
    version = int(election.get("version") or 0)
    election["version"] = version + 1
    lib.write_json_versioned(election_path(pdir, election.get("round")), election, version)
    fresh = _read_project(pdir)
    reason = ("election quorum not reached: %d/%d candidates submitted platforms (need %d) "
              "within %ds" % (len(candidates), len(expected), quorum, waited))
    fresh["status"] = "paused"
    fresh["paused_reason"] = reason
    _update_project_election(fresh, election)
    _write_project(pdir, fresh)
    _emit(pdir, fresh, agent, client, session_id, "election.quorum_failed",
          reason,
          details={"round": election.get("round"), "quorum": quorum,
                   "expected_clients": expected, "candidates": candidates,
                   "joined_clients": joined, "missing_candidates": missing,
                   "waited_seconds": waited, "reason": "QUORUM_NOT_REACHED"}, config=config)
    return election


def _advance_locked(pdir, project: dict, agent: str, client: str, session_id: str,
                    config: dict, now=None) -> dict:
    election = read_election(pdir)
    if not election:
        return {}
    phase_value = election.get("phase")
    now_dt = now or lib.now_utc()
    now_ts = int(now_dt.timestamp())
    if phase_value == PHASE_EXECUTION:
        _transfer_closure_locked(pdir, project, agent, client, session_id,
                                 config, now)
        return election
    if phase_value == PHASE_INTEGRATING and not _planner_client_active(
            pdir, project, config, now):
        # 封盘后的宽限期内先不要重选举：宿主会在 90s 时唤醒 planner 来整合，
        # 立刻重选举会抢在唤醒之前把 planner 清掉（实测 36s 就被清）。
        grace = int(policy_for_project(config, project)["planner_grace_seconds"])
        sealed = _epoch(election.get("sealed_at"))
        if sealed is not None and now_ts - sealed < grace:
            return election
        # 止损：已经用完重选轮次仍然没有活着的 planner（probe/一次性会话常见），
        # 不要无限「重选举→fallback」循环把推进器拖死，直接终止并说明原因。
        pol = policy_for_project(config, project)
        if int(election.get("round") or 1) >= int(pol["max_rounds"]):
            return _abort_planner_unavailable(pdir, project, agent, client,
                                              session_id, config, now)
        return _reelect_locked(pdir, project, agent, client, session_id,
                               config, now)
    if phase_value == PHASE_CAMPAIGN:
        deadline = _epoch(election.get("campaign_deadline"))
        if deadline is not None and now_ts < deadline:
            return election
        # 法定人数看**参选者**（已提交 platform 的客户端），不是「入群但没交方案」的人。
        # 实测：分发后 3 个客户端都入了群却一份方案都没交，若按「到场」算就会误封盘。
        platforms = _candidate_map(pdir, int(election.get("round") or 1), project)
        quorum = int(election.get("quorum") or 0)
        if quorum > 0 and len(platforms) < quorum:
            joined = joined_clients(pdir)
            action = _hold_for_quorum(pdir, project, election, agent, client,
                                      session_id, config, now, sorted(platforms),
                                      joined, quorum)
            if action == "wait":
                return read_election(pdir)
            _abort_quorum(pdir, project, election, agent, client, session_id,
                          config, now, sorted(platforms), joined, quorum)
            return read_election(pdir)
        vote_deadline = _epoch(election.get("vote_deadline"))
        if len(platforms) <= 1 or vote_deadline is None or now_ts >= vote_deadline:
            _seal_locked(pdir, project, agent, client, session_id, config, now)
            return read_election(pdir)
        election["phase"] = PHASE_VOTE
        # 投票窗口从这里重新起算，并记录硬上限：30s 默认窗对一次性 CLI 太短
        # （实测 0 票封盘），投票期按未投票人数顺延到 vote_max_seconds。
        pol_now = policy_for_project(config, project)
        election["vote_deadline"] = lib.ts_add(lib.ts_str(now_dt),
                                               int(pol_now["vote_window_seconds"]))
        election["vote_hard_deadline"] = lib.ts_add(lib.ts_str(now_dt),
                                                    int(pol_now["vote_max_seconds"]))
        election["version"] = int(election.get("version") or 0) + 1
        lib.write_json_versioned(election_path(pdir, election["round"]), election,
                                 int(election.get("version") or 1) - 1)
        fresh = _read_project(pdir)
        _update_project_election(fresh, election)
        _write_project(pdir, fresh)
        _emit(pdir, fresh, agent, client, session_id, "election.vote_opened",
              "campaign closed; voting opened until %s" % election.get("vote_deadline"),
              details={"round": election.get("round"),
                       "vote_deadline": election.get("vote_deadline"),
                       "vote_hard_deadline": election.get("vote_hard_deadline")},
              config=config)
        return election
    if phase_value == PHASE_VOTE:
        deadline = _epoch(election.get("vote_deadline"))
        if deadline is not None and now_ts >= deadline:
            round_no = int(election.get("round") or 1)
            candidates = _candidate_map(pdir, round_no, project)
            ballots = _valid_ballots(pdir, round_no, candidates, election)
            hard = _epoch(election.get("vote_hard_deadline"))
            missing = len(candidates) - len(ballots)
            # 还有参选者没投、且没到硬上限 → 顺延投票窗口并记事件（别急着 metrics 封盘）。
            if missing > 0 and hard is not None and now_ts < hard:
                pol_now = policy_for_project(config, project)
                step = int(pol_now["vote_poll_seconds"])
                until = min(hard, now_ts + step)
                election["vote_deadline"] = lib.ts_add(lib.ts_str(now_dt), until - now_ts)
                version = int(election.get("version") or 0)
                election["version"] = version + 1
                lib.write_json_versioned(election_path(pdir, round_no), election, version)
                fresh = _read_project(pdir)
                _update_project_election(fresh, election)
                _write_project(pdir, fresh)
                _emit(pdir, fresh, agent, client, session_id, "election.vote_waiting",
                      "waiting for %d candidate(s) to vote; vote deadline extended to %s"
                      % (missing, election.get("vote_deadline")),
                      details={"round": round_no,
                               "candidates": sorted(candidates),
                               "voted_clients": sorted(canonical_client(b.get("voter_client"))
                                                       for b in ballots),
                               "vote_deadline": election.get("vote_deadline"),
                               "vote_hard_deadline": election.get("vote_hard_deadline")},
                      config=config)
                return read_election(pdir)
            _seal_locked(pdir, project, agent, client, session_id, config, now)
            return read_election(pdir)
    return election


def tick(pdir, project: dict | None = None, agent: str = "system",
         client: str = "system", session_id: str = "", config: dict | None = None,
         now=None) -> dict:
    """Advance campaign/vote deadlines; safe to call from enter/status/CLI."""
    with _project_lock(pdir, config or lib.DEFAULT_CONFIG):
        fresh = _read_project(pdir)
        if fresh.get("status") != "active":
            return read_election(pdir) or {}
        return _advance_locked(pdir, fresh, agent, client, session_id,
                               config or lib.DEFAULT_CONFIG, now)


def open_election(pdir, project: dict, agent: str, client: str, session_id: str,
                  config: dict) -> dict | None:
    """Open round 1 for an empty project (idempotent)."""
    pol = policy_for_project(config, project)
    if not enabled(config, project):
        return None
    with _project_lock(pdir, config):
        fresh = _read_project(pdir)
        if fresh.get("status") != "active":
            return read_election(pdir)
        if fresh.get("planner") or lib.all_tasks(pdir):
            return read_election(pdir)
        existing = read_election(pdir)
        round_no = 1
        if existing:
            if existing.get("phase") != PHASE_ABORTED:
                return existing
            # aborted 的旧轮是历史记录：重新分发同一 goal = 开新一轮选举
            # （复活的项目会走到这里；轮次 = 旧轮 + 1，应到名单用最新一次分发）。
            round_no = int(existing.get("round") or 1) + 1
        now = lib.now_utc()
        # 应到名单（分发时控制台落的记录）：有名单才有法定人数。
        roster = read_dispatch_roster(pdir, fresh, pol)
        # 竞选窗口必须容得下「串行派发 + CLI 冷启动」：实测 7 个客户端派发要 8 分钟，
        # 固定 120s 窗口内根本不可能凑齐 quorum。按应到数自适应（每客户端约 30s）。
        window = int(pol["campaign_window_seconds"])
        if roster:
            window = max(window, min(int(pol["campaign_max_seconds"]), 30 * len(roster)))
        election = {
            "round": round_no,
            "phase": PHASE_CAMPAIGN,
            "opened_by": agent,
            "opened_client": safe_client(client),
            "opened_at": _iso(now),
            "campaign_deadline": lib.ts_add(lib.ts_str(now), window),
            "vote_deadline": lib.ts_add(
                lib.ts_str(now),
                window + pol["vote_window_seconds"]),
            "campaign_window_seconds": window,
            "policy": pol,
            "version": 1,
        }
        if len(roster) >= 2:
            election["expected_clients"] = roster
            election["quorum"] = quorum_for(len(roster), pol)
        election_path(pdir, round_no).parent.mkdir(parents=True, exist_ok=True)
        lib.create_json_exclusive(election_path(pdir, round_no), election)
        fresh.setdefault("policy", {})["election"] = pol
        _update_project_election(fresh, election)
        _write_project(pdir, fresh)
        _emit(pdir, fresh, agent, client, session_id, "election.opened",
              "election round %s opened (campaign until %s)"
              % (round_no, election["campaign_deadline"]),
              details={"round": round_no, "campaign_deadline": election["campaign_deadline"],
                       "vote_deadline": election["vote_deadline"]}, config=config)
        return election


def verify_result(pdir, round_no: int) -> dict:
    """Recompute the seal inputs; reject a tampered/mismatched result."""
    result = read_result(pdir, round_no)
    if not isinstance(result, dict):
        raise lib.SwarmError("ELECTION_SEAL_INVALID",
                             "result.json is missing for round %s" % round_no,
                             lib.EXIT_CONFLICT, {"round": round_no})
    pdigest = platforms_digest(pdir, round_no)
    bdigest = ballots_digest(pdir, round_no)
    if result.get("platforms_digest") != pdigest:
        raise lib.SwarmError("ELECTION_SEAL_INVALID",
                             "platform digest does not match result.json",
                             lib.EXIT_CONFLICT,
                             {"round": round_no,
                              "expected": result.get("platforms_digest"),
                              "actual": pdigest})
    if result.get("ballots_digest") != bdigest:
        raise lib.SwarmError("ELECTION_SEAL_INVALID",
                             "ballot digest does not match result.json",
                             lib.EXIT_CONFLICT,
                             {"round": round_no,
                              "expected": result.get("ballots_digest"),
                              "actual": bdigest})
    return result


def finish_integration(pdir, project: dict, agent: str, client: str, session_id: str,
                       config: dict, plan_sources: list[str] | None = None,
                       absorption: dict | None = None) -> dict:
    """Mark integration complete; only the elected planner may call."""
    with _project_lock(pdir, config):
        fresh = _read_project(pdir)
        election = read_election(pdir)
        if not election or election.get("phase") != PHASE_INTEGRATING:
            raise lib.SwarmError("ELECTION_NOT_ACTIVE",
                                 "election is not in integrating phase",
                                 lib.EXIT_CONFLICT)
        verify_result(pdir, int(election.get("round") or 1))
        if fresh.get("planner") != agent:
            raise lib.SwarmError("PLANNER_LEASE_MISMATCH",
                                 "only the elected planner may finish integration",
                                 lib.EXIT_CONFLICT)
        if len(lib.all_tasks(pdir)) == 0:
            raise lib.SwarmError("ELECTION_IN_PROGRESS",
                                 "create at least one task before finishing integration",
                                 lib.EXIT_CONFLICT)
        sources = [safe_client(x) for x in (plan_sources or []) if x]
        if not sources:
            sources = [safe_client(d.get("author_client"))
                       for d in read_platforms(pdir, election["round"])]
        fresh["plan_sources"] = sorted(set(sources))
        if absorption:
            path = pathlib.Path(pdir) / "proposal-absorption.json"
            lib.write_json(path, absorption)
        election["phase"] = PHASE_EXECUTION
        election["integrated_at"] = lib.ts_str()
        election["version"] = int(election.get("version") or 0) + 1
        lib.write_json_versioned(election_path(pdir, election["round"]), election,
                                 int(election.get("version") or 1) - 1)
        _update_project_election(fresh, election)
        _write_project(pdir, fresh)
        _emit(pdir, fresh, agent, client, session_id, "plan.integrated",
              "final plan integrated from %d platform(s)" % len(sources),
              details={"round": election["round"], "plan_sources": fresh["plan_sources"]},
              config=config)
        _release_plan_lease_locked(pdir)
        return {"phase": phase(fresh), "plan_sources": fresh["plan_sources"]}


# ---------------------------------------------------------------------------
# 查询 / 注意力
# ---------------------------------------------------------------------------


def _agents(pdir) -> list[dict]:
    directory = pathlib.Path(pdir) / "agents"
    if not directory.is_dir():
        return []
    out = []
    for path in sorted(directory.glob("*.json")):
        try:
            doc = lib.read_json(path)
        except (OSError, ValueError, lib.SwarmError):
            continue
        if isinstance(doc, dict):
            out.append(doc)
    return out


def _agent_active(pdir, agent_id: str, config: dict, now=None) -> bool:
    agent = lib.read_agent(pdir, agent_id)
    if agent is None:
        return False
    last = _epoch(agent.get("last_seen"))
    if last is None:
        return False
    stale = int(lib.config_get(config or {}, "defaults.agent_stale_seconds", 900) or 900)
    return last >= int((now or lib.now_utc()).timestamp()) - stale


def _active_coordinators(pdir, config: dict, now=None) -> list[tuple[str, str]]:
    now_ts = int((now or lib.now_utc()).timestamp())
    stale = int(lib.config_get(config or {}, "defaults.agent_stale_seconds", 900) or 900)
    rows = []
    for agent in _agents(pdir):
        if lib.agent_role(agent) != "coordinator":
            continue
        last = _epoch(agent.get("last_seen"))
        if last is None or last < now_ts - stale:
            continue
        rows.append((agent.get("agent_id"), lib.normalize_client(agent.get("client"))))
    rows.sort(key=lambda row: (row[0] if row[0] else "", row[1] if row[1] else ""))
    return rows


def planner_client(project: dict, pdir=None, config=None, now=None) -> str | None:
    explicit = project.get("planner_client") if isinstance(project, dict) else None
    if explicit:
        return safe_client(explicit)
    if pdir is not None:
        created_by = project.get("created_by")
        if created_by and _agent_active(pdir, created_by, config or lib.DEFAULT_CONFIG, now):
            agent = lib.read_agent(pdir, created_by)
            if agent is not None:
                return safe_client(agent.get("client"))
        active = _active_coordinators(pdir, config or lib.DEFAULT_CONFIG, now)
        if active:
            return active[0][1]
    return None


def planner_agent(project: dict) -> str | None:
    value = project.get("planner") if isinstance(project, dict) else None
    return value or None


def attention_routing_active(project: dict, pdir, config, now=None) -> bool:
    """True when a planner client exists and at least one agent is active."""
    if not isinstance(project, dict) or project.get("status") != "active":
        return False
    client_id = planner_client(project, pdir, config, now)
    if not client_id:
        return False
    now_ts = int((now or lib.now_utc()).timestamp())
    stale = int(lib.config_get(config or {}, "defaults.agent_stale_seconds", 900) or 900)
    for agent in _agents(pdir):
        if safe_client(agent.get("client")) != client_id:
            continue
        last = _epoch(agent.get("last_seen"))
        if last is not None and last >= now_ts - stale:
            return True
    return False


def mark_attention_fallback(pdir, project: dict, agent: str, client: str,
                            session_id: str, config: dict) -> bool:
    """Emit attention.fallback once when the planner client has gone stale."""
    target = planner_client(project, pdir, config)
    if not target or attention_routing_active(project, pdir, config):
        return False
    marker = pathlib.Path(pdir) / "board" / "attention-fallback.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    try:
        lib.create_json_exclusive(marker, {"planner_client": target,
                                           "at": lib.ts_str()})
    except FileExistsError:
        return False
    _emit(pdir, project, agent, client, session_id, "attention.fallback",
          "planner client %s is stale; attention routing falls back"
          % target, details={"planner_client": target}, config=config)
    return True


def closure_owner(project: dict, pdir=None, config=None, now=None) -> str | None:
    explicit = project.get("closure_owner") if isinstance(project, dict) else None
    if explicit and pdir is not None and _agent_active(pdir, explicit, config or lib.DEFAULT_CONFIG, now):
        return explicit
    planner = project.get("planner")
    if planner and pdir is not None and _agent_active(pdir, planner, config or lib.DEFAULT_CONFIG, now):
        return planner
    created_by = project.get("created_by")
    if created_by and pdir is not None and _agent_active(pdir, created_by, config or lib.DEFAULT_CONFIG, now):
        return created_by
    active = _active_coordinators(pdir, config or lib.DEFAULT_CONFIG, now) if pdir is not None else []
    return active[0][0] if active else (planner or created_by)


def misrouted_gates(pdir, project: dict, config: dict) -> list[dict]:
    target = planner_client(project, pdir, config)
    if not target:
        return []
    out = []
    for task in lib.all_tasks(pdir):
        if task.get("status") != "needs_approval":
            continue
        claim_file = lib.claim_path(pdir, task.get("task_id"))
        if not claim_file.is_file():
            continue
        try:
            claim = lib.read_json(claim_file)
        except (OSError, ValueError, lib.SwarmError):
            continue
        if claim.get("agent_id") != target and safe_client(claim.get("client")) != target:
            out.append({"task_id": task.get("task_id"),
                        "claim_agent": claim.get("agent_id"),
                        "claim_client": safe_client(claim.get("client")),
                        "planner_client": target})
    return out


def status_payload(pdir, project: dict, config: dict) -> dict:
    election = read_election(pdir) or {}
    round_no = int(election.get("round") or 1)
    platforms = read_platforms(pdir, round_no) if election else []
    ballots = read_ballots(pdir, round_no) if election else []
    result = read_result(pdir, round_no) if election else None
    return {
        "enabled": enabled(config, project),
        "phase": phase(project) or election.get("phase") or PHASE_NONE,
        "round": round_no if election else None,
        "campaign_deadline": election.get("campaign_deadline"),
        "vote_deadline": election.get("vote_deadline"),
        "platforms": [{"client": safe_client(p.get("author_client")),
                       "agent": p.get("author_agent"),
                       "score": _score_platform(p),
                       "score_detail": score_breakdown(p),
                       "tasks": len(p.get("tasks") or [])} for p in platforms],
        "ballots": [{"voter_client": safe_client(b.get("voter_client")),
                     "voted_for": safe_client(b.get("voted_for"))} for b in ballots],
        "result": result,
        "planner": project.get("planner"),
        "planner_client": project.get("planner_client"),
        "plan_sources": project.get("plan_sources") or [],
        "closure_owner": project.get("closure_owner"),
        "quorum": election.get("quorum"),
        "expected_clients": election.get("expected_clients") or [],
        "joined_clients": joined_clients(pdir) if election else [],
        "abort_reason": election.get("abort_reason"),
        "aborted_at": election.get("aborted_at"),
        "paused_reason": project.get("paused_reason"),
        "attention_target": planner_client(project, pdir, config),
        "misrouted_gates": misrouted_gates(pdir, project, config),
    }


def wait_status(project: dict) -> str | None:
    value = phase(project)
    if value == PHASE_ABORTED:
        # 人数不够终止：调用方要当错误上报，不能继续当「等待中」。
        return "quorum_failed"
    if value == PHASE_CAMPAIGN:
        return "campaign"
    if value == PHASE_VOTE:
        return "voting"
    if value in (PHASE_SEALED, PHASE_INTEGRATING):
        return "integrating"
    return None
