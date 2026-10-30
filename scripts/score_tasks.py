#!/usr/bin/env python3
"""Explainable task scoring, recommendation and digital pheromone management.

Commands
--------
recommend  [--limit 5] [--explore RATIO] [--seed N]
explain    --task T
pheromone add --kind K --tags a,b [--tasks T-001,T-002] [--p0 0.8]
              [--lambda L] [--note TEXT] --evidence PATH [PATH ...]
pheromone list
pheromone prune
"""

from __future__ import annotations

import copy
import hashlib
import random
import sys

import swarmlib as lib


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def _agent_doc(pdir, project_id, agent, client):
    doc = lib.read_agent(pdir, agent)
    if doc is None:
        doc = {
            "agent_id": agent,
            "client": lib.normalize_client(client),
            "capabilities": [],
            "max_concurrency": 1,
            "current_tasks": [],
        }
    return doc


def _claimable_tasks(pdir, project, agent_doc):
    tasks_by_id = lib.read_profile_tasks(lib.all_tasks(pdir))
    claimable = []
    for task in lib.all_tasks(pdir):
        if task.get("status") != "ready" or task.get("claim") is not None:
            continue
        if lib.claim_path(pdir, task.get("task_id")).is_file():
            continue
        ok, _problems = lib.task_deps_satisfied(pdir, task, tasks_by_id)
        if not ok:
            continue
        policy = project.get("policy") or {}
        if (task.get("risk_level") == "high"
                and policy.get("require_verification", True)
                and not (task.get("approval") or {}).get("approved_by")):
            continue
        if task.get("task_id") in (agent_doc.get("current_tasks") or []):
            continue
        claimable.append(task)
    return claimable


def _seed_for(project_id, agent_id, explicit=None):
    if explicit is not None:
        return int(explicit)
    digest = hashlib.sha256(
        ("%s|%s|%s" % (project_id, agent_id, lib.day_of(lib.ts_str())))
        .encode("utf-8")).hexdigest()
    return int(digest[:16], 16)


def _candidate_row(item, pick, explore):
    task = item["task"]
    score = item["score"]
    return {
        "task_id": task.get("task_id"),
        "title": task.get("title"),
        "type": task.get("type"),
        "status": task.get("status"),
        "priority": task.get("priority"),
        "risk_level": task.get("risk_level"),
        "estimated_cost": task.get("estimated_cost"),
        "benefit": task.get("benefit"),
        "deadline": task.get("deadline"),
        "required_capabilities": task.get("required_capabilities") or [],
        "capability_coverage": score["capability_coverage"],
        "components": score["components"],
        "base": score["base"],
        "score": score["score"],
        "pheromone_boost": score["pheromone_boost"],
        "pheromone_signals": score["pheromone_signals"],
        "final": score["final"],
        "exploration_pick": explore is not None
        and task.get("task_id") == explore["task"].get("task_id"),
        "recommended": pick is not None
        and task.get("task_id") == pick["task"].get("task_id"),
    }


# --------------------------------------------------------------------------- #
# recommend / explain
# --------------------------------------------------------------------------- #

def cmd_recommend(args, ctx):
    agent = ctx.require_agent()
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    config = ctx.config
    agent_doc = _agent_doc(pdir, project["project_id"], agent, ctx.client)
    tasks = _claimable_tasks(pdir, project, agent_doc)
    signals = lib.all_pheromone_signals(pdir)
    scored = []
    for task in tasks:
        scored.append({"task": task,
                       "score": lib.score_task(task, agent_doc, project,
                                               config, signals)})
    scored.sort(key=lambda item: item["score"]["final"], reverse=True)
    try:
        pool_size = int(lib.config_get(config, "exploration.pool_size", 5))
    except (TypeError, ValueError):
        pool_size = 5
    pool = scored[: max(1, pool_size)]
    exploit = pool[0] if pool else None
    explore = next((item for item in scored
                    if lib.is_exploration_candidate(item["task"],
                                                    item["score"]["components"])),
                   None)
    ratio = lib.exploration_ratio(project, config,
                                  getattr(args, "explore", None))
    seed = _seed_for(project["project_id"], agent, getattr(args, "seed", None))
    strategy = getattr(args, "pick", None) or "score"
    if strategy not in ("score", "random", "explore"):
        raise lib.SwarmError("SEMANTIC_INVALID",
                             "invalid --pick %r (allowed: score, random, explore)"
                             % strategy, lib.EXIT_USAGE)
    try:
        top_k = int(getattr(args, "top_k", 5) or 5)
    except (TypeError, ValueError):
        top_k = 5
    top_k = max(1, top_k)
    pick_pool = scored[:min(top_k, len(scored))]
    if strategy == "random" and pick_pool:
        rng = random.Random(seed)
        weights = [max(float(item["score"]["final"]), 0.05)
                   for item in pick_pool]
        target = rng.random() * sum(weights)
        pick = pick_pool[-1]
        cumulative = 0.0
        for item, weight in zip(pick_pool, weights):
            cumulative += weight
            if target <= cumulative:
                pick = item
                break
    elif strategy == "explore":
        preferred = [item for item in pick_pool
                     if lib.is_exploration_candidate(item["task"],
                                                     item["score"]["components"])
                     or float(item["score"]["capability_coverage"]) < 0.5]
        pick = preferred[0] if preferred else exploit
    else:
        pick = exploit
    alternatives = [item["task"].get("task_id") for item in pick_pool
                    if pick is None
                    or item["task"].get("task_id") != pick["task"].get("task_id")]
    pick_info = {"strategy": strategy, "seed": seed, "top_k": top_k,
                 "chosen_task_id": pick["task"].get("task_id") if pick else None,
                 "alternatives": alternatives}
    limit = int(getattr(args, "limit", 5) or 5)
    candidates = [_candidate_row(item, pick, explore)
                  for item in scored[: max(1, limit)]]
    data = {
        "candidates": candidates,
        "exploit_pick": exploit["task"].get("task_id") if exploit else None,
        "explore_pick": explore["task"].get("task_id") if explore else None,
        "recommended": pick["task"].get("task_id") if pick else None,
        "phase_ratio": round(ratio, 6),
        "seed": seed,
        "pool_size": pool_size,
        "agent_id": agent,
        "phase": project.get("phase"),
        "claimable_count": len(tasks),
        "pick": pick_info,
    }
    lines = ["recommended: %s (phase_ratio=%.2f seed=%s)"
             % (data["recommended"], data["phase_ratio"], data["seed"])]
    for row in candidates:
        lines.append("%s%-8s final=%+.3f boost=%+.3f  %s"
                     % ("* " if row["recommended"] else "  ",
                        row["task_id"], row["final"], row["pheromone_boost"],
                        row["title"]))
    if not candidates:
        lines = ["no claimable tasks"]
    return lib.Result("score_tasks.recommend", project["project_id"], data, lines)


def cmd_explain(args, ctx):
    agent = ctx.require_agent()
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    config = ctx.config
    task = lib.read_task(pdir, args.task)
    agent_doc = _agent_doc(pdir, project["project_id"], agent, ctx.client)
    signals = lib.all_pheromone_signals(pdir)
    result = lib.score_task(task, agent_doc, project, config, signals)
    data = {
        "task_id": task.get("task_id"),
        "agent_id": agent,
        "inputs": {
            "priority": task.get("priority"),
            "benefit": task.get("benefit"),
            "estimated_cost": task.get("estimated_cost"),
            "deadline": task.get("deadline"),
            "created_at": task.get("created_at"),
            "required_capabilities": task.get("required_capabilities") or [],
            "agent_capabilities": agent_doc.get("capabilities") or [],
            "agent_current_tasks": agent_doc.get("current_tasks") or [],
            "agent_max_concurrency": agent_doc.get("max_concurrency"),
        },
        "components": result["components"],
        "weights": result["weights"],
        "base": result["base"],
        "score": result["score"],
        "pheromone_boost": result["pheromone_boost"],
        "pheromone_signals": result["pheromone_signals"],
        "final": result["final"],
        "phase": project.get("phase"),
        "phase_ratio": round(lib.exploration_ratio(project, config), 6),
    }
    lines = ["%s final=%+.3f (score=%+.3f boost=%+.3f)"
             % (task.get("task_id"), data["final"], data["score"],
                data["pheromone_boost"])]
    for key in ("capability", "priority", "urgency", "benefit", "cost", "load"):
        lines.append("  %-10s component=%.4f weight=%.2f"
                     % (key, data["components"][key],
                        float(data["weights"].get(key) or 0)))
    lines.append("  base=%.4f normalized_score=%.4f"
                 % (data["base"], data["score"]))
    return lib.Result("score_tasks.explain", project["project_id"], data, lines)


# --------------------------------------------------------------------------- #
# pheromone
# --------------------------------------------------------------------------- #

def cmd_pheromone_add(args, ctx):
    agent = ctx.require_agent()
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    config = ctx.config
    kind = args.kind
    if kind not in lib.PHEROMONE_KINDS:
        raise lib.SwarmError("SEMANTIC_INVALID",
                             "unknown pheromone kind %r" % kind,
                             lib.EXIT_USAGE, {"kind": kind})
    tags = [item.strip() for item in (args.tags or "").split(",") if item.strip()]
    bad = [item for item in tags if item not in lib.CAPABILITIES]
    if bad:
        raise lib.SwarmError("SEMANTIC_INVALID",
                             "invalid capability tags: %s"
                             % ", ".join(bad),
                             lib.EXIT_USAGE, {"tags": bad})
    task_ids = [item.strip() for item in (args.tasks or "").split(",")
                if item.strip()]
    tasks_by_id = lib.read_profile_tasks(lib.all_tasks(pdir))
    for task_id in task_ids:
        if not lib.TASK_ID_RE.match(task_id):
            raise lib.SwarmError("SEMANTIC_INVALID",
                                 "invalid task id %r" % task_id,
                                 lib.EXIT_USAGE, {"task_id": task_id})
        if task_id not in tasks_by_id:
            raise lib.SwarmError("TASK_NOT_FOUND",
                                 "task %r does not exist" % task_id,
                                 lib.EXIT_NOT_FOUND, {"task_id": task_id})
    evidence = list(getattr(args, "evidence", None) or [])
    if not evidence:
        raise lib.SwarmError(
            "SEMANTIC_INVALID",
            "pheromone signals require at least one --evidence (evidence or "
            "it is not a signal)",
            lib.EXIT_USAGE)
    try:
        p0 = float(args.p0) if args.p0 is not None else 0.8
    except (TypeError, ValueError):
        raise lib.SwarmError("SEMANTIC_INVALID", "--p0 must be a number",
                             lib.EXIT_USAGE)
    if not (0.0 < p0 <= 1.0):
        raise lib.SwarmError("SEMANTIC_INVALID", "--p0 must be in (0, 1]",
                             lib.EXIT_USAGE, {"p0": p0})
    if args.lambda_ is not None:
        try:
            lam = float(args.lambda_)
        except (TypeError, ValueError):
            raise lib.SwarmError("SEMANTIC_INVALID", "--lambda must be a number",
                                 lib.EXIT_USAGE)
    else:
        lam = float(lib.config_get(config,
                                   "pheromone.decay_lambda_by_kind." + kind,
                                   0.005))
    if lam < 0:
        raise lib.SwarmError("SEMANTIC_INVALID", "--lambda must be >= 0",
                             lib.EXIT_USAGE, {"lambda": lam})
    now = lib.ts_str()
    signal = {
        "signal_id": "PH-000",
        "project_id": project["project_id"],
        "kind": kind,
        "capability_tags": tags,
        "task_ids": task_ids,
        "p0": p0,
        "lambda": lam,
        "created_at": now,
        "updated_at": now,
        "note": args.note or "",
        "evidence_refs": evidence,
        "agent_id": agent,
        "version": 1,
    }
    errors = lib.validate_doc("pheromone", signal)
    if errors:
        raise lib.SwarmError("SCHEMA_INVALID",
                             "pheromone signal is invalid: %s"
                             % "; ".join(errors[:5]),
                             lib.EXIT_USAGE, {"errors": errors})

    def build(signal_id):
        generated = copy.deepcopy(signal)
        generated["signal_id"] = signal_id
        return generated

    with lib.lock(pdir, "project", timeout=lib.lock_timeout_of(config),
                  stale_seconds=lib.stale_lock_of(config)):
        written = lib.allocate_numbered(pdir, "pheromone", build)
    lib.emit_event(pdir, project["project_id"], agent, ctx.client, ctx.session_id,
                   "pheromone.adjusted",
                   "recorded %s %s (p0=%.2f lambda=%.4f)"
                   % (written["signal_id"], kind, p0, lam),
                   details={"signal_id": written["signal_id"], "kind": kind,
                            "p0": p0, "lambda": lam,
                            "capability_tags": tags, "task_ids": task_ids},
                   evidence=evidence, config=config)
    data = {"signal": written}
    lines = ["recorded %s (%s p0=%.2f lambda=%.4f)"
             % (written["signal_id"], kind, p0, lam)]
    return lib.Result("score_tasks.pheromone.add", project["project_id"], data,
                      lines)


def cmd_pheromone_list(args, ctx):
    lib.require_home(ctx.home)
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    now = lib.now_utc()
    rows = []
    for signal in lib.all_pheromone_signals(pdir):
        strength = lib.signal_strength(signal, now)
        try:
            age = lib.age_days(signal.get("created_at"), now)
        except ValueError:
            age = 0.0
        row = dict(signal)
        row["strength"] = round(strength, 6)
        row["age_days"] = round(age, 4)
        rows.append(row)
    rows.sort(key=lambda row: row.get("signal_id") or "")
    data = {"signals": rows, "count": len(rows)}
    lines = ["%s %-18s p0=%.3f strength=%.4f age=%.1fd %s"
             % (row.get("signal_id"), row.get("kind"), row.get("p0"),
                row["strength"], row["age_days"], row.get("note"))
             for row in rows]
    if not lines:
        lines = ["no pheromone signals"]
    return lib.Result("score_tasks.pheromone.list", project["project_id"], data,
                      lines)


def cmd_pheromone_prune(args, ctx):
    agent = ctx.require_agent()
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    config = ctx.config
    now = lib.now_utc()
    try:
        threshold = float(lib.config_get(config,
                                         "pheromone.prune_below_strength", 0.05))
    except (TypeError, ValueError):
        threshold = 0.05
    try:
        max_age = float(lib.config_get(config,
                                       "pheromone.prune_older_than_days", 30))
    except (TypeError, ValueError):
        max_age = 30.0
    archive = lib.pheromone_dir(pdir) / "archive"
    pruned = []
    kept = []
    with lib.lock(pdir, "project", timeout=lib.lock_timeout_of(config),
                  stale_seconds=lib.stale_lock_of(config)):
        for signal in lib.all_pheromone_signals(pdir):
            strength = lib.signal_strength(signal, now)
            try:
                age = lib.age_days(signal.get("created_at"), now)
            except ValueError:
                age = 0.0
            if strength < threshold and age > max_age:
                archive.mkdir(parents=True, exist_ok=True)
                target = archive / (signal.get("signal_id") + ".json")
                moved = copy.deepcopy(signal)
                moved["updated_at"] = lib.ts_str()
                lib.write_json(target, moved)
                lib.pheromone_path(pdir, signal.get("signal_id")).unlink()
                pruned.append({"signal_id": signal.get("signal_id"),
                               "strength": round(strength, 6),
                               "age_days": round(age, 4)})
            else:
                kept.append(signal.get("signal_id"))
    if pruned:
        lib.emit_event(pdir, project["project_id"], agent, ctx.client,
                       ctx.session_id, "pheromone.adjusted",
                       "pruned %d pheromone signal(s)" % len(pruned),
                       details={"pruned": pruned, "archive": "board/pheromone/archive"},
                       config=config)
    data = {"pruned": pruned, "kept": kept,
            "prune_below_strength": threshold,
            "prune_older_than_days": max_age}
    lines = ["pruned %d signal(s); kept %d" % (len(pruned), len(kept))]
    return lib.Result("score_tasks.pheromone.prune", project["project_id"], data,
                      lines)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def add_subcommands(subparsers, top):
    recommend = lib.add_subcommand(subparsers, "recommend",
                                   "rank claimable tasks with exploration")
    recommend.add_argument("--limit", type=int, default=5)
    recommend.add_argument("--explore", type=float)
    recommend.add_argument("--seed", type=int)
    recommend.add_argument("--pick", choices=["score", "random", "explore"],
                           default="score")
    recommend.add_argument("--top-k", dest="top_k", type=int, default=5)
    recommend.set_defaults(handler=cmd_recommend)

    explain = lib.add_subcommand(subparsers, "explain",
                                 "component-by-component score breakdown")
    explain.add_argument("--task", required=True)
    explain.set_defaults(handler=cmd_explain)

    pheromone = subparsers.add_parser(
        "pheromone", help="digital pheromone signals",
        description="Digital pheromone signals",
        parents=[lib.common_parent_parser()])
    pheromone_sub = pheromone.add_subparsers(dest="pheromone_command")
    add = pheromone_sub.add_parser("add", help="record a signal",
                                   parents=[lib.common_parent_parser()])
    add.add_argument("--kind", required=True)
    add.add_argument("--tags", default="")
    add.add_argument("--tasks", default="")
    add.add_argument("--p0", type=float)
    add.add_argument("--lambda", dest="lambda_", type=float)
    add.add_argument("--note", default="")
    add.add_argument("--evidence", nargs="+", required=True)
    add.set_defaults(handler=cmd_pheromone_add)
    list_cmd = pheromone_sub.add_parser("list", help="list signals with decay",
                                       parents=[lib.common_parent_parser()])
    list_cmd.set_defaults(handler=cmd_pheromone_list)
    prune = pheromone_sub.add_parser("prune", help="archive stale signals",
                                     parents=[lib.common_parent_parser()])
    prune.set_defaults(handler=cmd_pheromone_prune)


def _handler(args, ctx):
    handler = getattr(args, "handler", None)
    if handler is None:
        raise lib.SwarmError(
            "USAGE",
            "a subcommand is required: recommend|explain|pheromone "
            "add|list|prune",
            lib.EXIT_USAGE)
    if args.subcommand == "pheromone":
        command = "score_tasks.pheromone.%s" % (
            getattr(args, "pheromone_command", None) or "")
    else:
        command = "score_tasks.%s" % args.subcommand
    result = handler(args, ctx)
    result.command = command
    return result


def main(argv=None):
    return lib.run("score_tasks", __doc__, add_subcommands, _handler, argv)


if __name__ == "__main__":
    sys.exit(main())
