#!/usr/bin/env python3
"""Publish events, decisions, handoffs and heartbeats to the shared board.

Commands
--------
emit       --type TYPE --summary TEXT [--task T] [--details JSON|@FILE] [--evidence PATH ...]
tail       [--limit N] [--since TS] [--task T] [--type TYPE]
decision   --file DECISION_JSON
handoff    --file HANDOFF_JSON
heartbeat
"""

from __future__ import annotations

import copy
import json
import pathlib
import sys

import swarmlib as lib


def _load_object(path, label):
    doc = lib.read_json(path)
    if not isinstance(doc, dict):
        raise lib.SwarmError("SCHEMA_INVALID",
                             "%s must contain a JSON object: %s" % (label, path),
                             lib.EXIT_USAGE, {"path": str(path)})
    return doc


def _placeholder(value):
    if not isinstance(value, str):
        return True
    if not value.strip():
        return True
    return "{{" in value or "___" in value


def _parse_details(raw):
    if raw is None:
        return {}
    text = str(raw)
    if text.startswith("@"):
        path = pathlib.Path(text[1:])
        if not path.is_file():
            raise lib.SwarmError("NOT_FOUND", "details file not found: %s" % path,
                                 lib.EXIT_NOT_FOUND, {"path": str(path)})
        text = path.read_text(encoding="utf-8-sig")
    try:
        doc = json.loads(text)
    except ValueError as exc:
        raise lib.SwarmError("SCHEMA_INVALID",
                             "--details must be valid JSON: %s" % exc,
                             lib.EXIT_USAGE)
    if not isinstance(doc, dict):
        raise lib.SwarmError("SCHEMA_INVALID",
                             "--details must be a JSON object", lib.EXIT_USAGE)
    return doc


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #

def cmd_emit(args, ctx):
    agent = ctx.require_agent()
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    config = ctx.config
    event_type = args.type
    if event_type not in lib.EVENT_TYPES:
        raise lib.SwarmError("SEMANTIC_INVALID",
                             "unknown event type %r" % event_type,
                             lib.EXIT_USAGE, {"type": event_type})
    task_id = getattr(args, "task", None)
    if task_id:
        if not lib.TASK_ID_RE.match(task_id):
            raise lib.SwarmError("SEMANTIC_INVALID",
                                 "invalid task id %r" % task_id,
                                 lib.EXIT_USAGE, {"task_id": task_id})
        lib.read_task(pdir, task_id)
    details = _parse_details(getattr(args, "details", None))
    evidence = list(getattr(args, "evidence", None) or [])
    event = lib.emit_event(pdir, project["project_id"], agent, ctx.client,
                           ctx.session_id, event_type, args.summary,
                           task_id=task_id, details=details,
                           evidence=evidence, config=config)
    skipped = event is None
    data = {"event": event, "skipped": skipped}
    lines = (["skipped duplicate heartbeat"] if skipped else
             ["%s %s" % (event_type, args.summary)])
    return lib.Result("publish_event.emit", project["project_id"], data, lines)


def cmd_tail(args, ctx):
    lib.require_home(ctx.home)
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    since = getattr(args, "since", None)
    if since is not None:
        try:
            lib.parse_ts(since)
        except ValueError:
            raise lib.SwarmError("SEMANTIC_INVALID",
                                 "--since must be YYYY-MM-DDTHH:MM:SSZ",
                                 lib.EXIT_USAGE, {"since": since})
    events = []
    for event in lib.iter_events(pdir):
        if since and event.get("ts", "") < since:
            continue
        if args.task and event.get("task_id") != args.task:
            continue
        if args.type and event.get("type") != args.type:
            continue
        events.append(event)
    limit = int(getattr(args, "limit", 20) or 20)
    events = events[-max(1, limit):]
    data = {"events": events, "count": len(events)}
    lines = ["%s %-18s %-24s %s"
             % (event.get("ts"), event.get("type"),
                event.get("task_id") or "-", event.get("summary"))
             for event in events]
    if not lines:
        lines = ["no events match the filter"]
    return lib.Result("publish_event.tail", project["project_id"], data, lines)


def _normalize_decision(doc, project_id, agent_id):
    decision = copy.deepcopy(doc)
    decision["decision_id"] = "D-000"
    decision["project_id"] = project_id
    if _placeholder(decision.get("proposed_by")):
        decision["proposed_by"] = agent_id
    decision["proposed_at"] = lib.ts_str()
    decision.setdefault("status", "proposed")
    decision.setdefault("options", [])
    decision.setdefault("decision", "")
    decision.setdefault("rationale", "")
    decision.setdefault("evidence", [])
    decision.setdefault("dissent", [])
    decision.setdefault("affected_tasks", [])
    decision.setdefault("decided_by", None)
    decision.setdefault("decided_at", None)
    if decision.get("status") == "decided":
        if _placeholder(decision.get("decided_by")):
            decision["decided_by"] = agent_id
        if not decision.get("decided_at") or _placeholder(decision.get("decided_at")):
            decision["decided_at"] = lib.ts_str()
    decision["version"] = 1
    return decision


def cmd_decision(args, ctx):
    agent = ctx.require_agent()
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    config = ctx.config
    doc = _load_object(args.file, "decision")
    decision = _normalize_decision(doc, project["project_id"], agent)
    errors = lib.validate_doc("decision", decision)
    if errors:
        raise lib.SwarmError("SCHEMA_INVALID",
                             "decision is invalid: %s" % "; ".join(errors[:5]),
                             lib.EXIT_USAGE, {"errors": errors})

    def build(decision_id):
        generated = copy.deepcopy(decision)
        generated["decision_id"] = decision_id
        return generated

    with lib.lock(pdir, "project", timeout=lib.lock_timeout_of(config),
                  stale_seconds=lib.stale_lock_of(config)):
        written = lib.allocate_numbered(pdir, "decision", build)
    lib.emit_event(pdir, project["project_id"], agent, ctx.client, ctx.session_id,
                   "decision.recorded",
                   "recorded %s: %s" % (written["decision_id"],
                                        written.get("title")),
                   details={"decision_id": written["decision_id"],
                            "title": written.get("title"),
                            "status": written.get("status")},
                   evidence=list(written.get("evidence") or []), config=config)
    data = {"decision": written}
    lines = ["recorded %s: %s" % (written["decision_id"], written.get("title"))]
    return lib.Result("publish_event.decision", project["project_id"], data, lines)


def _normalize_handoff(doc, project_id, agent_id):
    handoff = copy.deepcopy(doc)
    handoff["handoff_id"] = "H-000"
    handoff["project_id"] = project_id
    handoff["from_agent"] = agent_id
    handoff["created_at"] = lib.ts_str()
    handoff.setdefault("to_agent", None)
    handoff.setdefault("completed_work", [])
    artifact_paths = []
    for item in handoff.get("artifact_paths") or []:
        artifact_paths.append(str(item).replace("\\", "/"))
    handoff["artifact_paths"] = artifact_paths
    handoff.setdefault("open_issues", [])
    handoff.setdefault("risks", [])
    handoff.setdefault("recommended_next_steps", [])
    handoff.setdefault("unverified_assumptions", [])
    verification = handoff.get("verification")
    if not isinstance(verification, dict):
        verification = {"status": "partial", "notes": ""}
    verification.setdefault("status", "partial")
    verification.setdefault("notes", "")
    handoff["verification"] = verification
    handoff["version"] = 1
    return handoff


def cmd_handoff(args, ctx):
    agent = ctx.require_agent()
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    config = ctx.config
    doc = _load_object(args.file, "handoff")
    handoff = _normalize_handoff(doc, project["project_id"], agent)
    task_id = handoff.get("task_id")
    if _placeholder(task_id) or not lib.TASK_ID_RE.match(str(task_id)):
        raise lib.SwarmError(
            "SCHEMA_INVALID",
            "handoff.task_id must be a concrete task id (got %r)" % (task_id,),
            lib.EXIT_USAGE, {"task_id": task_id})
    task = lib.read_task(pdir, task_id)
    claim = None
    claim_file = lib.claim_path(pdir, task_id)
    if claim_file.is_file():
        claim = lib.read_json(claim_file)
    if claim is None:
        raise lib.SwarmError(
            "LEASE_LOST",
            "a handoff requires a live claim on %s by %s" % (task_id, agent),
            lib.EXIT_CONFLICT, {"task_id": task_id})
    if claim.get("agent_id") != agent:
        raise lib.SwarmError(
            "LEASE_LOST",
            "%s is held by %s, not %s" % (task_id, claim.get("agent_id"), agent),
            lib.EXIT_CONFLICT,
            {"task_id": task_id, "holder": claim.get("agent_id")})
    # An expired-but-not-yet-taken-over claim may still record a recovery
    # handoff: that is exactly the interrupted-agent scenario a handoff serves.
    declaration = handoff.get("claim_fencing_token")
    if isinstance(declaration, str) and not _placeholder(declaration):
        if declaration != claim.get("fencing_token"):
            raise lib.SwarmError(
                "LEASE_LOST",
                "handoff fencing token %r does not match the live claim %r"
                % (declaration, claim.get("fencing_token")),
                lib.EXIT_CONFLICT, {"task_id": task_id})
    handoff["claim_fencing_token"] = claim.get("fencing_token")
    errors = lib.validate_doc("handoff", handoff)
    if errors:
        raise lib.SwarmError("SCHEMA_INVALID",
                             "handoff is invalid: %s" % "; ".join(errors[:5]),
                             lib.EXIT_USAGE, {"errors": errors})

    def build(handoff_id, seq):
        generated = copy.deepcopy(handoff)
        generated["handoff_id"] = handoff_id
        return generated

    with lib.lock(pdir, "project", timeout=lib.lock_timeout_of(config),
                  stale_seconds=lib.stale_lock_of(config)):
        written, seq, path = lib.allocate_handoff(pdir, task_id, build)
    lib.emit_event(pdir, project["project_id"], agent, ctx.client, ctx.session_id,
                   "handoff.created",
                   "created %s for %s (seq %d)"
                   % (written["handoff_id"], task_id, seq),
                   task_id=task_id,
                   details={"handoff_id": written["handoff_id"],
                            "handoff_seq": seq,
                            "to_agent": written.get("to_agent")},
                   config=config)
    data = {"handoff": written, "handoff_seq": seq, "path": str(path)}
    lines = ["created %s for %s (seq %d)"
             % (written["handoff_id"], task_id, seq)]
    return lib.Result("publish_event.handoff", project["project_id"], data, lines)


def cmd_heartbeat(args, ctx):
    agent = ctx.require_agent()
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    config = ctx.config
    doc, _created = lib.ensure_agent(pdir, project["project_id"], agent,
                                     ctx.client, session_id=ctx.session_id,
                                     config=config)
    # v1.13.8: heartbeat is the liveness signal, so leases follow it. First
    # heal any current_tasks entries whose claim was retired elsewhere
    # (takeover/verify); the liveness auto-renew itself runs once at command
    # dispatch (lib.run) and reports through the envelope's auto_renewed.
    healed = lib.reconcile_agent_tasks(pdir, agent)
    event = lib.emit_event(pdir, project["project_id"], agent, ctx.client,
                           ctx.session_id, "agent.heartbeat",
                           "heartbeat from %s (%s)" % (agent, ctx.client),
                           details={"status": doc.get("status"),
                                    "reconciled": healed},
                           config=config)
    data = {"agent_id": agent, "event": event, "skipped": event is None,
            "last_seen": lib.ts_str(),
            "reconciled": healed}
    lines = ["heartbeat %s%s" % (agent, " (suppressed)" if event is None else "")]
    if healed:
        lines.append("reconciled current_tasks (no live claim): %s"
                     % ", ".join(healed))
    return lib.Result("publish_event.heartbeat", project["project_id"], data,
                      lines)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def add_subcommands(subparsers, top):
    emit = lib.add_subcommand(subparsers, "emit", "append one event")
    emit.add_argument("--type", required=True)
    emit.add_argument("--summary", required=True)
    emit.add_argument("--task")
    emit.add_argument("--details")
    emit.add_argument("--evidence", nargs="+")
    emit.set_defaults(handler=cmd_emit)

    tail = lib.add_subcommand(subparsers, "tail", "read recent events")
    tail.add_argument("--limit", type=int, default=20)
    tail.add_argument("--since")
    tail.add_argument("--task")
    tail.add_argument("--type")
    tail.set_defaults(handler=cmd_tail)

    decision = lib.add_subcommand(subparsers, "decision",
                                  "record a public decision")
    decision.add_argument("--file", required=True)
    decision.set_defaults(handler=cmd_decision)

    handoff = lib.add_subcommand(subparsers, "handoff", "record a handoff")
    handoff.add_argument("--file", required=True)
    handoff.set_defaults(handler=cmd_handoff)

    heartbeat = lib.add_subcommand(subparsers, "heartbeat",
                                   "refresh agent last_seen (deduped per 60s)")
    heartbeat.set_defaults(handler=cmd_heartbeat)


def _handler(args, ctx):
    handler = getattr(args, "handler", None)
    if handler is None:
        raise lib.SwarmError(
            "USAGE",
            "a subcommand is required: emit|tail|decision|handoff|heartbeat",
            lib.EXIT_USAGE)
    return handler(args, ctx)


def main(argv=None):
    return lib.run("publish_event", __doc__, add_subcommands, _handler, argv)


if __name__ == "__main__":
    sys.exit(main())
