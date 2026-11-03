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
PHASES = (PHASE_NONE, PHASE_CAMPAIGN, PHASE_VOTE, PHASE_SEALED,
          PHASE_INTEGRATING, PHASE_EXECUTION, PHASE_OFF)

DEFAULT_POLICY = {
    "mode": "auto",
    "campaign_window_seconds": 120,
    "vote_window_seconds": 30,
    "max_rounds": 3,
    "require_plan_approval": False,
    "activity_window_seconds": 180,
}

PLATFORM_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


# ---------------------------------------------------------------------------
# 配置 / 项目字段
# ---------------------------------------------------------------------------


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
    out["mode"] = str(out.get("mode") or "auto").lower()
    if out["mode"] not in ("auto", "on", "off"):
        out["mode"] = "auto"
    out["require_plan_approval"] = bool(out.get("require_plan_approval", False))
    return out


def policy_for_project(config: dict | None, project: dict | None = None) -> dict:
    """Project policy.election if frozen, else config defaults."""
    if isinstance(project, dict):
        frozen = (project.get("policy") or {}).get("election")
        if isinstance(frozen, dict) and frozen:
            merged = policy(config)
            merged.update({k: v for k, v in frozen.items() if k in DEFAULT_POLICY})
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
    value = safe_client(client)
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
    return ballots_dir(pdir, round_no) / ("ballot-%s.json" % safe_client(client))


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


def _score_platform(doc: dict) -> float:
    """Deterministic 0-100 platform score (tie-break only)."""
    score = 0.0
    goal = doc.get("goal_refinement") if isinstance(doc.get("goal_refinement"), dict) else {}
    outcomes = [x for x in (goal.get("outcomes") or []) if str(x).strip()]
    acceptance = [x for x in (goal.get("acceptance_criteria") or []) if str(x).strip()]
    tasks = [t for t in (doc.get("tasks") or []) if isinstance(t, dict)]
    score += 20.0 if outcomes else 0.0
    score += 10.0 if acceptance else 0.0
    score += min(10.0, len(tasks) * 1.5)
    atomic = 0
    for task in tasks:
        outputs = task.get("outputs") or []
        acc = task.get("acceptance_criteria") or []
        objective = str(task.get("objective") or "")
        if len(outputs) <= 4 and len(acc) <= 6 and len(objective) <= 400:
            atomic += 1
    score += 20.0 * (atomic / len(tasks) if tasks else 0.0)
    deps = [d for t in tasks for d in (t.get("dependencies") or [])]
    score += 15.0 if tasks and not deps else (10.0 if tasks else 0.0)
    risks = [r for r in (goal.get("risks") or []) if isinstance(r, dict) and r.get("mitigation")]
    score += 10.0 if risks else 0.0
    score += 10.0 if doc.get("rationale") else 0.0
    return round(min(100.0, score), 3)


def _candidate_map(pdir, round_no: int, project: dict) -> dict[str, dict]:
    out = {}
    for doc in _valid_platform_docs(pdir, round_no, project):
        cid = safe_client(doc.get("author_client"))
        out[cid] = doc
    return out


def _valid_ballots(pdir, round_no: int, candidates: dict[str, dict],
                   election: dict) -> list[dict]:
    deadline = _epoch(election.get("vote_deadline"))
    out = []
    for ballot in read_ballots(pdir, round_no):
        if ballot.get("round") != round_no:
            continue
        voter = safe_client(ballot.get("voter_client"))
        if voter not in candidates:
            continue
        target = safe_client(ballot.get("voted_for"))
        if target not in candidates:
            continue
        agent = lib.read_agent(pdir, ballot.get("voter_agent") or "")
        if agent is None or lib.agent_role(agent) != "coordinator":
            continue
        if lib.normalize_client(agent.get("client")) != voter:
            continue
        voted = _epoch(ballot.get("voted_at"))
        if deadline is not None and (voted is None or voted > deadline):
            continue
        out.append(ballot)
    # one ballot per client: keep the earliest voted_at (tie: lexicographic agent)
    best = {}
    for ballot in out:
        voter = safe_client(ballot.get("voter_client"))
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
        if lib.normalize_client(agent_doc.get("client")) != voter:
            raise lib.SwarmError("ELECTION_NOT_ELIGIBLE",
                                 "agent client does not match voter_client",
                                 lib.EXIT_USAGE)
        if voter not in candidates:
            raise lib.SwarmError("ELECTION_NOT_ELIGIBLE",
                                 "client %s did not submit a platform" % voter,
                                 lib.EXIT_USAGE)
        target = safe_client(voted_for)
        if target not in candidates:
            raise lib.SwarmError("ELECTION_NOT_ELIGIBLE",
                                 "voted_for %s is not a valid platform" % target,
                                 lib.EXIT_USAGE)
        reason = str(reason or "")[:100]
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


def _select_winner(pdir, round_no: int, project: dict, election: dict):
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
        return candidates[winner], tally, ballots, "acclamation"
    if best_votes == 0:
        scored = sorted(
            candidates.items(),
            key=lambda item: (-_score_platform(item[1]), item[0]))
        return candidates[scored[0][0]], tally, ballots, "metrics"
    top = [cid for cid, count in tally.items() if count == best_votes]
    if len(top) == 1:
        return candidates[top[0]], tally, ballots, "plurality"
    top.sort(key=lambda cid: (-_score_platform(candidates[cid]), cid))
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
    winner_platform, tally, ballots, method = _select_winner(pdir, round_no, project, election)
    platforms = read_platforms(pdir, round_no)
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
    if method in ("acclamation", "fallback"):
        event_type = "election.acclaimed"
    if method == "fallback":
        event_type = "election.fallback"
    _emit(pdir, fresh, agent, client, session_id, event_type,
          "election sealed: planner=%s (%s)" % (winner_client, method),
          details={"round": round_no, "winner_client": winner_client,
                   "winner_agent": winner_agent, "method": method,
                   "tally": tally, "platforms_digest": pdigest,
                   "ballots_digest": bdigest}, config=config)
    return result


def _advance_locked(pdir, project: dict, agent: str, client: str, session_id: str,
                    config: dict, now=None) -> dict:
    election = read_election(pdir)
    if not election:
        return {}
    phase_value = election.get("phase")
    now_ts = int((now or lib.now_utc()).timestamp())
    if phase_value == PHASE_EXECUTION:
        _transfer_closure_locked(pdir, project, agent, client, session_id,
                                 config, now)
        return election
    if phase_value == PHASE_INTEGRATING and not _planner_client_active(
            pdir, project, config, now):
        return _reelect_locked(pdir, project, agent, client, session_id,
                               config, now)
    if phase_value == PHASE_CAMPAIGN:
        deadline = _epoch(election.get("campaign_deadline"))
        if deadline is not None and now_ts < deadline:
            return election
        platforms = _candidate_map(pdir, int(election.get("round") or 1), project)
        vote_deadline = _epoch(election.get("vote_deadline"))
        if len(platforms) <= 1 or vote_deadline is None or now_ts >= vote_deadline:
            _seal_locked(pdir, project, agent, client, session_id, config, now)
            return read_election(pdir)
        election["phase"] = PHASE_VOTE
        election["version"] = int(election.get("version") or 0) + 1
        lib.write_json_versioned(election_path(pdir, election["round"]), election,
                                 int(election.get("version") or 1) - 1)
        fresh = _read_project(pdir)
        _update_project_election(fresh, election)
        _write_project(pdir, fresh)
        _emit(pdir, fresh, agent, client, session_id, "election.vote_opened",
              "campaign closed; voting opened until %s" % election.get("vote_deadline"),
              details={"round": election.get("round"),
                       "vote_deadline": election.get("vote_deadline")},
              config=config)
        return election
    if phase_value == PHASE_VOTE:
        deadline = _epoch(election.get("vote_deadline"))
        if deadline is not None and now_ts >= deadline:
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
        if existing:
            return existing
        round_no = 1
        now = lib.now_utc()
        election = {
            "round": round_no,
            "phase": PHASE_CAMPAIGN,
            "opened_by": agent,
            "opened_client": safe_client(client),
            "opened_at": _iso(now),
            "campaign_deadline": lib.ts_add(lib.ts_str(now), pol["campaign_window_seconds"]),
            "vote_deadline": lib.ts_add(
                lib.ts_str(now),
                pol["campaign_window_seconds"] + pol["vote_window_seconds"]),
            "policy": pol,
            "version": 1,
        }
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
                       "tasks": len(p.get("tasks") or [])} for p in platforms],
        "ballots": [{"voter_client": safe_client(b.get("voter_client")),
                     "voted_for": safe_client(b.get("voted_for"))} for b in ballots],
        "result": result,
        "planner": project.get("planner"),
        "planner_client": project.get("planner_client"),
        "plan_sources": project.get("plan_sources") or [],
        "closure_owner": project.get("closure_owner"),
        "attention_target": planner_client(project, pdir, config),
        "misrouted_gates": misrouted_gates(pdir, project, config),
    }


def wait_status(project: dict) -> str | None:
    value = phase(project)
    if value == PHASE_CAMPAIGN:
        return "campaign"
    if value == PHASE_VOTE:
        return "voting"
    if value in (PHASE_SEALED, PHASE_INTEGRATING):
        return "integrating"
    return None
