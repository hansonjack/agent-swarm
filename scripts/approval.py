#!/usr/bin/env python3
"""Ask the user once per project: the v1.4 single-point human approval gate.

A real run had ``T-007`` (manual inspection gate) and ``T-008`` (Spreado publish
approval) both in ``needs_approval``; ZCode CLI, DSH Web and WorkBuddy each asked
the user "approve publishing?" on their own, so one decision showed up as three
questions. ``needs_approval`` carried no requester / lease / idempotency
semantics. This CLI makes the *question* a shared project resource:

* one ``asked`` approval per project (attempting a second one fails with exit 3
  ``APPROVAL_PENDING`` and names the holder - do NOT ask the user again);
* one question may cover several tasks (``--also T-008,T-009``), merging one
  decision chain into a single user prompt;
* ``ask`` is idempotent for the same task (``deduplicated: true``);
* the answer is recorded once (CAS) and replayed as ``task.approved`` /
  ``task.rejected`` events; repeating it fails without changing state.

Commands
--------
ask     --task T [--also T-008,T-009] [--summary TEXT] [--ttl 1800]
status  [--task T]
answer  --task T --decision approve|reject --by "user:<id>" [--note TEXT] [--relay]
cancel  --task T --reason TEXT

Records live at ``<project>/approvals/<main task id>.json`` and are validated
against ``schemas/approval.schema.json``. The project lock makes "scan for the
single asked question + create the new one" atomic; no O_EXCL id allocation is
needed because the id is ``AP-<main task id>``.

Exit codes: 0 ok, 2 approval-not-pending/usage, 3 approval conflict (pending,
already answered, not owner, expired), 4 project/task/approval not found.
"""

from __future__ import annotations

import argparse
import copy
import pathlib
import re
import sys

import swarmlib as lib
import election as election_mod


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def _validate_task_id(task_id):
    if not lib.TASK_ID_RE.match(task_id or ""):
        raise lib.SwarmError(
            "SEMANTIC_INVALID",
            "invalid task id %r (expected T-<3+ digits>, e.g. T-007)" % (task_id,),
            lib.EXIT_USAGE, {"task_id": task_id})


def _split_task_ids(value):
    return [part.strip() for part in (value or "").split(",") if part.strip()]


def _validate_agent(agent):
    if not lib.AGENT_ID_RE.match(agent or ""):
        raise lib.SwarmError(
            "SEMANTIC_INVALID",
            "invalid agent id %r (expected A-<client>-<slug>, e.g. "
            "A-zcode-01)" % (agent,), lib.EXIT_USAGE, {"agent_id": agent})


def _context(ctx):
    lib.require_home(ctx.home)
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    return project, pdir, ctx.config


def _default_summary(pdir, task_ids):
    parts = []
    for task_id in task_ids:
        try:
            task = lib.read_task(pdir, task_id)
        except lib.SwarmError:
            parts.append(task_id)
            continue
        title = task.get("title") or task_id
        parts.append("%s %s" % (task_id, title))
    # v1.10 question discipline (borrowed from dsh-superagent's "one concrete
    # question at a time" + reply word ceiling): the default question must
    # itself stay one answerable line. Degrade to ids only, then cap the id
    # list, before ever exceeding the word budget.
    tail = "。批准后这些任务会推进到 ready；拒绝会置为 cancelled。是否批准？"
    summary = "需要用户批准：%s%s" % ("；".join(parts), tail)
    if lib.word_count(summary) > lib.APPROVAL_MAX_WORDS:
        summary = "需要用户批准：%s%s" % ("、".join(task_ids), tail)
    if lib.word_count(summary) > lib.APPROVAL_MAX_WORDS:
        shown = "、".join(task_ids[:10])
        extra = len(task_ids) - 10
        summary = "需要用户批准：%s%s%s" % (
            shown, "（等 %d 个）" % extra if extra > 0 else "", tail)
    return summary[:2000]


def _find_approval(pdir, task_id):
    """Locate the record covering *task_id*; return ``(path, doc)`` or ``(None, None)``.

    Prefer the record that is actually waiting for the user (the file named after
    *task_id* may be a stale answered record while the current question is a
    merged one filed under another task).
    """
    direct_path = lib.approval_path(pdir, task_id)
    direct = None
    if direct_path.is_file():
        direct = lib.read_json(direct_path)
        if direct.get("status") == "asked":
            return direct_path, direct
    for path in sorted(lib.approvals_dir(pdir).glob("*.json")):
        if not path.is_file():
            continue
        try:
            doc = lib.read_json(path)
        except lib.SwarmError:
            continue
        if (isinstance(doc, dict) and doc.get("status") == "asked"
                and task_id in (doc.get("tasks") or [])):
            return path, doc
    if direct is not None:
        return direct_path, direct
    for path in sorted(lib.approvals_dir(pdir).glob("*.json")):
        if not path.is_file():
            continue
        try:
            doc = lib.read_json(path)
        except lib.SwarmError:
            continue
        if isinstance(doc, dict) and task_id in (doc.get("tasks") or []):
            return path, doc
    return None, None


def _approval_pending_error(holder):
    return lib.SwarmError(
        "APPROVAL_PENDING",
        "project %s already has a pending user question %s asked by %s until %s "
        "(tasks %s); do NOT ask the user again - wait for it to be answered or "
        "expire, then re-check approval.py status"
        % (holder.get("project_id"), holder.get("approval_id"),
           holder.get("requester_agent"), holder.get("expires_at"),
           ", ".join(holder.get("tasks") or [])),
        lib.EXIT_CONFLICT,
        {"approval_id": holder.get("approval_id"),
         "holder_agent": holder.get("requester_agent"),
         "holder_client": holder.get("client"),
         "holder_tasks": list(holder.get("tasks") or []),
         "asked_at": holder.get("asked_at"),
         "expires_at": holder.get("expires_at"),
         "summary": holder.get("summary"),
         "next": "wait / answer %s with approval.py answer, or let it expire"
                 % holder.get("approval_id")})


def _terminal_error(doc):
    return lib.SwarmError(
        "APPROVAL_ALREADY_ANSWERED",
        "approval %s is already %s (decision=%r by %r at %s); a repeated answer "
        "never changes state - read approval.py status for the recorded answer"
        % (doc.get("approval_id"), doc.get("status"), doc.get("decision"),
           doc.get("answered_by"), doc.get("answered_at")),
        lib.EXIT_CONFLICT,
        {"approval_id": doc.get("approval_id"), "status": doc.get("status"),
         "decision": doc.get("decision"),
         "answered_by": doc.get("answered_by"),
         "answered_by_agent": doc.get("answered_by_agent"),
         "answered_at": doc.get("answered_at")})


def _expired_error(doc, now):
    return lib.SwarmError(
        "APPROVAL_EXPIRED",
        "approval %s expired at %s without an answer; run approval.py ask again "
        "to open a fresh question before asking the user"
        % (doc.get("approval_id"), doc.get("expires_at")),
        lib.EXIT_CONFLICT,
        {"approval_id": doc.get("approval_id"),
         "status": "expired",
         "asked_at": doc.get("asked_at"),
         "expires_at": doc.get("expires_at"),
         "now": lib.ts_str(now)})


def _not_owner_error(doc, agent):
    return lib.SwarmError(
        "APPROVAL_NOT_OWNER",
        "%s asked this question (approval %s); only the requester may record "
        "the user's answer - if the user answered in another client, re-run with "
        "--relay to declare that explicitly"
        % (doc.get("requester_agent"), doc.get("approval_id")),
        lib.EXIT_CONFLICT,
        {"approval_id": doc.get("approval_id"),
         "requester_agent": doc.get("requester_agent"),
         "agent_id": agent,
         "relay_required": True,
         "hint": "approval.py answer --task %s --decision approve|reject "
                 "--agent %s --by \"user:<id>\" --relay"
                 % (doc.get("tasks")[0] if doc.get("tasks") else "<task>", agent)})


# --------------------------------------------------------------------------- #
# ask
# --------------------------------------------------------------------------- #

def cmd_ask(args, ctx):
    agent = ctx.require_agent()
    _validate_agent(agent)
    project, pdir, config = _context(ctx)
    main_task = args.task
    _validate_task_id(main_task)
    # v1.12 attention routing: only the planner client may ask the user.
    _target = election_mod.planner_client(project, pdir, config)
    if _target and ctx.client != _target:
        if election_mod.attention_routing_active(project, pdir, config):
            raise lib.SwarmError(
                "ATTENTION_NOT_ROUTED",
                "approval questions must be asked by the planner client %s"
                % _target,
                lib.EXIT_POLICY,
                {"planner_client": _target, "client": ctx.client})
        election_mod.mark_attention_fallback(
            pdir, project, agent, ctx.client, ctx.session_id, config)
    task_ids = []
    for task_id in [main_task] + _split_task_ids(getattr(args, "also", None)):
        _validate_task_id(task_id)
        if task_id not in task_ids:
            task_ids.append(task_id)
    try:
        ttl = int(getattr(args, "ttl", lib.APPROVAL_DEFAULT_TTL_SECONDS))
    except (TypeError, ValueError):
        raise lib.SwarmError("USAGE", "--ttl must be a non-negative integer",
                             lib.EXIT_USAGE)
    if ttl < 0:
        raise lib.SwarmError("USAGE", "--ttl must be a non-negative integer",
                             lib.EXIT_USAGE)
    summary = (getattr(args, "summary", None) or "").strip()
    if not summary:
        summary = _default_summary(pdir, task_ids)
    else:
        # v1.10: a custom --summary goes to the user as *the* question, so it
        # must be one answerable question within the word ceiling. Reports and
        # multi-question bundles are rejected with actionable guidance.
        problems = lib.approval_summary_problems(summary)
        if problems:
            raise lib.SwarmError(
                "APPROVAL_SUMMARY_INVALID",
                "approval summary must be one concrete question: %s"
                % "; ".join(problems),
                lib.EXIT_USAGE,
                {"problems": problems,
                 "max_words": lib.APPROVAL_MAX_WORDS})
    lib.ensure_project_active(project, pdir)
    now = lib.now_utc()
    asked_at = lib.ts_str(now)
    timeout = lib.lock_timeout_of(config)
    stale = lib.stale_lock_of(config)
    with lib.lock(pdir, "project", timeout=timeout, stale_seconds=stale):
        # Release the single-question slot from silently expired records first.
        lib.expire_approvals(pdir, now)
        missing, not_pending = [], []
        for task_id in task_ids:
            if not lib.task_path(pdir, task_id).is_file():
                missing.append(task_id)
                continue
            task = lib.read_task(pdir, task_id)
            if task.get("status") != "needs_approval":
                not_pending.append({"task_id": task_id,
                                    "status": task.get("status")})
        if missing:
            raise lib.SwarmError(
                "TASK_NOT_FOUND",
                "task(s) %s not found in project %s"
                % (", ".join(missing), project["project_id"]),
                lib.EXIT_NOT_FOUND, {"tasks": missing,
                                     "project_id": project["project_id"]})
        if not_pending:
            raise lib.SwarmError(
                "APPROVAL_NOT_PENDING",
                "only needs_approval tasks can be in one approval request; not "
                "pending: %s" % ", ".join("%s(%s)" % (row["task_id"],
                                                      row["status"])
                                          for row in not_pending),
                lib.EXIT_USAGE,
                {"tasks": task_ids, "not_pending": not_pending,
                 "hint": "move the task to needs_approval first "
                         "(validate_task.py transition --to needs_approval)"})
        # Idempotency: asking again for a task that is already covered returns
        # the existing record instead of opening a second user question.
        existing = None
        for task_id in task_ids:
            _path, candidate = _find_approval(pdir, task_id)
            if candidate is not None and lib.is_approval_active(candidate, now):
                existing = candidate
                break
        if existing is not None:
            data = {"approval": existing, "deduplicated": True,
                    "must_prompt_user": False,
                    "requested_tasks": task_ids,
                    "task_id": main_task}
            lines = [
                "approval %s already asked by %s until %s covers %s"
                % (existing.get("approval_id"),
                   existing.get("requester_agent"),
                   existing.get("expires_at"),
                   ", ".join(existing.get("tasks") or [])),
                "deduplicated: do NOT ask the user again; answer the existing "
                "question or let it expire",
            ]
            return lib.Result("approval.ask", project["project_id"], data, lines)
        # Project-level single point: at most one unexpired asked record.
        holder = lib.active_approval(pdir, now)
        if holder is not None:
            raise _approval_pending_error(holder)
        # v1.5: only the atomic claimant of every covered task may open a user
        # question. This is what gives human review / publish a single owner.
        unclaimed, taken = [], []
        for task_id in task_ids:
            claim_file = lib.claim_path(pdir, task_id)
            claim = lib.read_json(claim_file) if claim_file.is_file() else None
            if claim is None or lib.claim_is_expired(claim, now):
                unclaimed.append(task_id)
            elif claim.get("agent_id") != agent:
                taken.append({"task_id": task_id,
                              "holder": claim.get("agent_id"),
                              "lease_until": claim.get("lease_until")})
        if unclaimed:
            raise lib.SwarmError(
                "CLAIM_REQUIRED",
                "claim the approval task(s) first so one agent owns the user "
                "question: %s" % ", ".join(unclaimed),
                lib.EXIT_CONFLICT,
                {"tasks": task_ids, "unclaimed": unclaimed,
                 "hint": "claim_task.py claim --task <task> --agent %s" % agent})
        if taken:
            raise lib.SwarmError(
                "CLAIM_TAKEN",
                "another agent already owns the approval task: %s"
                % ", ".join("%s(%s)" % (row["task_id"], row["holder"])
                            for row in taken),
                lib.EXIT_CONFLICT,
                {"tasks": task_ids, "taken": taken,
                 "hint": "do NOT ask the user; wait for the holder or take over "
                         "the expired claim"})
        doc = {
            "approval_id": "AP-" + main_task,
            "project_id": project["project_id"],
            "tasks": task_ids,
            "requester_agent": agent,
            "client": ctx.client,
            "asked_at": asked_at,
            "expires_at": lib.ts_add(asked_at, ttl),
            "status": "asked",
            "summary": summary[:2000],
            "decision": None,
            "answered_by": None,
            "answered_by_agent": None,
            "answered_at": None,
            "note": None,
            "schema_version": 1,
            "version": 1,
        }
        errors = lib.validate_doc("approval", doc)
        if errors:
            raise lib.SwarmError(
                "SCHEMA_INVALID",
                "generated approval request is invalid: %s" % "; ".join(errors[:5]),
                lib.EXIT_USAGE, {"errors": errors})
        lib.write_json(lib.approval_path(pdir, main_task), doc)
    data = {"approval": doc, "deduplicated": False, "must_prompt_user": True,
            "requested_tasks": task_ids, "task_id": main_task,
            "path": "approvals/%s.json" % main_task}
    lines = [
        "asked %s for %s (requester=%s, expires %s)"
        % (doc["approval_id"], ", ".join(task_ids), agent, doc["expires_at"]),
        "now ask the user ONCE; when the answer arrives run approval.py answer "
        "--task %s --decision approve|reject --by \"user:<id>\""
        % main_task,
    ]
    return lib.Result("approval.ask", project["project_id"], data, lines)


# --------------------------------------------------------------------------- #
# status
# --------------------------------------------------------------------------- #

def cmd_status(args, ctx):
    project, pdir, config = _context(ctx)
    del config
    now = lib.now_utc()
    task_filter = getattr(args, "task", None)
    if task_filter is not None:
        _validate_task_id(task_filter)
    requests = []
    for doc in lib.all_approvals(pdir):
        if task_filter is not None and task_filter not in (doc.get("tasks") or []):
            continue
        row = copy.deepcopy(doc)
        row["active"] = lib.is_approval_active(doc, now)
        row["expired"] = lib.approval_is_expired(doc, now)
        requests.append(row)
    state = lib.approval_state(pdir, now)
    data = {
        "project_id": project["project_id"],
        "count": len(requests),
        "requests": requests,
        "active": state["active"],
        "pending": state["pending"],
    }
    lines = ["approval status %s: %d request(s)" % (project["project_id"],
                                                    len(requests))]
    for row in requests:
        lines.append("  %s %s tasks=%s requester=%s expires=%s%s"
                     % (row.get("approval_id"), row.get("status"),
                        ",".join(row.get("tasks") or []),
                        row.get("requester_agent"), row.get("expires_at"),
                        "" if not row.get("active") else " [ACTIVE]"))
    for row in state["pending"]:
        lines.append("  needs_approval %s covered=%s"
                     % (row["task_id"], row["covered"]))
    if not requests and not state["pending"]:
        lines.append("  no approval requests and no needs_approval tasks")
    return lib.Result("approval.status", project["project_id"], data, lines)


# --------------------------------------------------------------------------- #
# answer
# --------------------------------------------------------------------------- #

def _release_gate_claim(pdir, task_id, approval_doc, decision, now):
    """Archive + delete the gate claim once the user has answered (review F10).

    The claim only existed so one agent owned the pending user question. Keeping
    it after ``approve`` left ``ready`` + claim (lint CLAIM_INCONSISTENT /
    ORPHAN_CLAIM) and after ``reject`` leaked a capacity slot on a cancelled
    task that nobody could release any more.
    """
    claim_file = lib.claim_path(pdir, task_id)
    if not claim_file.is_file():
        return None
    try:
        live = lib.read_json(claim_file)
    except lib.SwarmError:
        return None
    if not isinstance(live, dict) or not live.get("task_id"):
        return None
    if lib.claim_is_expired(live, now):
        status = "expired"
    else:
        status = "completed" if decision == "approve" else "released"
    record = copy.deepcopy(live)
    record["release_reason"] = "approval %s %s" % (
        approval_doc.get("approval_id"), decision)
    lib.archive_claim(pdir, record, status)
    try:
        claim_file.unlink()
    except OSError:
        pass
    return {"task_id": task_id, "agent_id": live.get("agent_id"),
            "fencing_token": live.get("fencing_token"), "status": status}


def cmd_answer(args, ctx):
    agent = ctx.require_agent()
    _validate_agent(agent)
    project, pdir, config = _context(ctx)
    task_id = args.task
    _validate_task_id(task_id)
    decision = args.decision
    by = (args.by or "").strip()
    if not by:
        raise lib.SwarmError("USAGE", "--by is required (e.g. --by \"user:jack\")",
                             lib.EXIT_USAGE)
    # F9: --by names the human, not a swarm participant. An agent id in --by was
    # how one agent could record "another agent approved" as if it were a user;
    # the answering agent is always recorded separately in answered_by_agent.
    if lib.AGENT_ID_RE.match(by):
        raise lib.SwarmError(
            "PERMISSION_DENIED",
            "--by must name the user whose decision this is, not a swarm agent "
            "id (%r); the answering agent is recorded in answered_by_agent" % by,
            lib.EXIT_POLICY,
            {"by": by, "agent_id": agent,
             "hint": "pass the human identity, e.g. --by \"user:<id>\""})
    note = getattr(args, "note", None)
    relay = bool(getattr(args, "relay", False))
    lib.ensure_project_active(project, pdir)
    now = lib.now_utc()
    stamp = lib.ts_str(now)
    target_status = "ready" if decision == "approve" else "cancelled"
    timeout = lib.lock_timeout_of(config)
    stale = lib.stale_lock_of(config)
    with lib.lock(pdir, "project", timeout=timeout, stale_seconds=stale):
        lib.expire_approvals(pdir, now)
        approval_file, doc = _find_approval(pdir, task_id)
        if doc is None:
            raise lib.SwarmError(
                "APPROVAL_NOT_FOUND",
                "no approval request covers task %s in project %s; run "
                "approval.py ask first" % (task_id, project["project_id"]),
                lib.EXIT_NOT_FOUND,
                {"task_id": task_id, "project_id": project["project_id"]})
        status = doc.get("status")
        if status in lib.APPROVAL_TERMINAL_STATUSES:
            if status == "expired":
                raise _expired_error(doc, now)
            raise _terminal_error(doc)
        if lib.approval_is_expired(doc, now):
            raise _expired_error(doc, now)
        if status != "asked":
            raise lib.SwarmError(
                "APPROVAL_NOT_FOUND",
                "approval %s is in unexpected status %r" % (doc.get("approval_id"),
                                                           status),
                lib.EXIT_NOT_FOUND,
                {"approval_id": doc.get("approval_id"), "status": status})
        if agent != doc.get("requester_agent") and not relay:
            raise _not_owner_error(doc, agent)
        # v1.5: the claimant owns the question. A requester who lost the claim
        # (expired/released/taken over) must reclaim before answering, unless
        # it is explicitly relaying the user answer from another client.
        if not relay:
            claim_file = lib.claim_path(pdir, task_id)
            claim = lib.read_json(claim_file) if claim_file.is_file() else None
            if (claim is None
                    or claim.get("agent_id") != agent
                    or lib.claim_is_expired(claim, now)):
                raise lib.SwarmError(
                    "LEASE_LOST",
                    "recording approval %s requires a live claim on %s held by "
                    "%s; reclaim it first (or use --relay when the user answered "
                    "in another client)"
                    % (doc.get("approval_id"), task_id, agent),
                    lib.EXIT_CONFLICT,
                    {"approval_id": doc.get("approval_id"), "task_id": task_id})
        relay_claims = []
        if relay:
            # F9: a relayed answer is recorded as the relay *source*, never as a
            # bare "user:" assertion. When the gate still has a live claim, the
            # holder is verified and recorded on the event so a fabricated relay
            # is auditable. A relay after the claim was released stays legal (the
            # user may answer in another client) but is reported as unanchored.
            for covered_task_id in doc.get("tasks") or []:
                claim_file = lib.claim_path(pdir, covered_task_id)
                if not claim_file.is_file():
                    continue
                live_claim = lib.read_json(claim_file)
                if lib.claim_is_expired(live_claim, now):
                    continue
                relay_claims.append({
                    "task_id": covered_task_id,
                    "agent_id": live_claim.get("agent_id"),
                    "fencing_token": live_claim.get("fencing_token")})
        relay_anchored = bool(relay_claims) if relay else None
        updated_tasks = []
        released_claims = []
        warnings = []
        if relay and not relay_anchored:
            warnings.append({
                "reason": "relayed answer has no live gate claim to anchor to; "
                          "recorded as relay source only",
                "relay_anchored": False,
                "tasks": list(doc.get("tasks") or [])})
        for covered_task_id in doc.get("tasks") or []:
            path = lib.task_path(pdir, covered_task_id)
            if not path.is_file():
                warnings.append({"task_id": covered_task_id,
                                 "reason": "task file missing; skipped"})
                continue
            current = lib.read_task(pdir, covered_task_id)
            if current.get("status") != "needs_approval":
                # Another client moved the task first: record a warning and keep
                # going instead of failing the whole (merged) decision.
                warnings.append({
                    "task_id": covered_task_id,
                    "reason": "not needs_approval any more; skipped",
                    "status": current.get("status")})
                continue
            merged = copy.deepcopy(current)
            merged["status"] = target_status
            if decision == "approve":
                merged["approval"] = {
                    "required": True,
                    "approved_by": by,
                    "approved_at": stamp,
                    "note": note or None,
                }
            # F10: the gate claim ends with the user's answer; both ready and
            # cancelled require claim = null.
            released = _release_gate_claim(pdir, covered_task_id, doc, decision,
                                           now)
            if released is not None:
                merged["claim"] = None
                released_claims.append(released)
            errors = lib.validate_doc("task", merged)
            if errors:
                raise lib.SwarmError(
                    "SCHEMA_INVALID",
                    "updated task %s is invalid: %s"
                    % (covered_task_id, "; ".join(errors[:5])),
                    lib.EXIT_USAGE, {"errors": errors,
                                     "task_id": covered_task_id})
            try:
                lib.write_json_versioned(path, merged, current.get("version"))
            except lib.SwarmError as exc:
                if exc.code != "VERSION_CONFLICT":
                    raise
                done = [row["task_id"] for row in updated_tasks]
                raise lib.SwarmError(
                    "VERSION_CONFLICT",
                    "task %s changed while recording approval %s; the approval "
                    "record was NOT answered - re-run answer (already updated: "
                    "%s)" % (covered_task_id, doc.get("approval_id"),
                             ", ".join(done) or "none"),
                    lib.EXIT_CONFLICT,
                    {"approval_id": doc.get("approval_id"),
                     "task_id": covered_task_id,
                     "updated_tasks": done,
                     "warnings": warnings,
                     "retry_hint": "re-run the same approval.py answer command"})
            updated_tasks.append({"task_id": covered_task_id,
                                  "from": "needs_approval",
                                  "to": target_status})
        approval_updated = copy.deepcopy(doc)
        approval_updated.update({
            "status": "approved" if decision == "approve" else "rejected",
            "decision": decision,
            "answered_by": by,
            "answered_by_agent": agent,
            "answered_at": stamp,
            "note": note,
        })
        written = lib.write_json_versioned(approval_file, approval_updated,
                                           doc.get("version"))
    # F10: drop the released gate claims from the holders' current_tasks (the
    # capacity slot must not leak after the gate is answered).
    for row in released_claims:
        lib.update_agent_tasks(pdir, row.get("agent_id"),
                               remove=row.get("task_id"))
    event_type = "task.approved" if decision == "approve" else "task.rejected"
    for row in updated_tasks:
        lib.emit_event(
            pdir, project["project_id"], agent, ctx.client, ctx.session_id,
            event_type,
            "%s needs_approval -> %s (approval %s %s by %s)"
            % (row["task_id"], target_status, doc.get("approval_id"),
               decision, by),
            task_id=row["task_id"],
            details={"approval_id": doc.get("approval_id"),
                     "decision": decision, "by": by,
                     # F9: --by is the recorded *source* of the decision; a
                     # relayed answer also carries the verified claim holder.
                     "by_source": "relay" if relay else "requester",
                     "answered_by_agent": agent, "relayed": relay,
                     "relay_anchored": relay_anchored,
                     "relay_claims": relay_claims,
                     "released_claims": released_claims,
                     "note": note,
                     "tasks": list(doc.get("tasks") or []),
                     "from": "needs_approval", "to": target_status},
            config=config)
    data = {"approval": written, "tasks": updated_tasks,
            "warnings": warnings, "relayed": relay,
            "by_source": "relay" if relay else "requester",
            "relay_anchored": relay_anchored,
            "relay_claims": relay_claims,
            "released_claims": released_claims,
            "decision": decision}
    lines = ["approval %s: %s by %s (answered_by_agent=%s%s)"
             % (written.get("approval_id"), decision, by, agent,
                ", relayed" if relay else "")]
    for row in updated_tasks:
        lines.append("  %s needs_approval -> %s" % (row["task_id"], target_status))
    for warning in warnings:
        if warning.get("task_id"):
            lines.append("  warning: %s %s"
                         % (warning["task_id"], warning["reason"]))
        else:
            lines.append("  warning: %s" % warning["reason"])
    return lib.Result("approval.answer", project["project_id"], data, lines)


# --------------------------------------------------------------------------- #
# cancel
# --------------------------------------------------------------------------- #

def cmd_cancel(args, ctx):
    agent = ctx.require_agent()
    _validate_agent(agent)
    project, pdir, config = _context(ctx)
    task_id = args.task
    _validate_task_id(task_id)
    reason = (args.reason or "").strip()
    if not reason:
        raise lib.SwarmError("USAGE", "--reason is required", lib.EXIT_USAGE)
    lib.ensure_project_active(project, pdir)
    now = lib.now_utc()
    timeout = lib.lock_timeout_of(config)
    stale = lib.stale_lock_of(config)
    with lib.lock(pdir, "project", timeout=timeout, stale_seconds=stale):
        lib.expire_approvals(pdir, now)
        approval_file, doc = _find_approval(pdir, task_id)
        if doc is None:
            raise lib.SwarmError(
                "APPROVAL_NOT_FOUND",
                "no approval request covers task %s in project %s"
                % (task_id, project["project_id"]),
                lib.EXIT_NOT_FOUND,
                {"task_id": task_id, "project_id": project["project_id"]})
        status = doc.get("status")
        if status in lib.APPROVAL_TERMINAL_STATUSES:
            if status == "expired":
                raise _expired_error(doc, now)
            raise _terminal_error(doc)
        if lib.approval_is_expired(doc, now):
            raise _expired_error(doc, now)
        if agent != doc.get("requester_agent"):
            raise _not_owner_error(doc, agent)
        updated = copy.deepcopy(doc)
        updated["status"] = "cancelled"
        updated["note"] = reason
        written = lib.write_json_versioned(approval_file, updated,
                                           doc.get("version"))
    data = {"approval": written, "cancelled": True, "reason": reason,
            "tasks_still_needs_approval": list(doc.get("tasks") or [])}
    lines = ["cancelled %s (the tasks stay needs_approval): %s"
             % (written.get("approval_id"), reason)]
    return lib.Result("approval.cancel", project["project_id"], data, lines)


# --------------------------------------------------------------------------- #
# 自动决策（策略 C 审批人机协同）
# --------------------------------------------------------------------------- #

_DRY_RUN_RE = re.compile(
    r"dry[- ]?run|不执行任何实际(删除|动作|操作)|不执行任何删除|no actual (deletion|delete|action)",
    re.IGNORECASE)


def _decide_approval(policy, summary, risk_levels):
    """返回 (decision|None, 理由)。None 表示留给人类在面板处理。"""
    policy = policy or {}
    if policy.get("auto_approve_dry_run", True) and _DRY_RUN_RE.search(summary or ""):
        return "approve", "dry-run 实现，无不可逆动作"
    allowed = [str(x).lower() for x in (policy.get("auto_approve_risk_levels") or ["low"])]
    levels = [str(x or "medium").lower() for x in risk_levels]
    if levels and all(level in allowed for level in levels):
        return "approve", "风险级别在自动批准白名单 %s" % allowed
    if policy.get("deny_when_unsafe") and any(level == "high" for level in levels):
        return "reject", "高风险且非 dry-run，按策略自动拒绝"
    return None, "需人工决策（风险 %s）" % "/".join(levels or ["?"])


def cmd_auto_decide(args, ctx):
    """按 defaults.approval 策略自动决策待审批，落账为 user:auto 自动决策。"""
    policy = (ctx.config.get("defaults") or {}).get("approval") or {}
    dry_run = bool(getattr(args, "dry_run", False))
    if not policy.get("auto_decide", True):
        return lib.Result("approval.auto-decide", None,
                          {"enabled": False, "dry_run": dry_run, "decisions": []},
                          ["auto-decide disabled by config defaults.approval.auto_decide=false"])
    home = ctx.home
    proj_root = pathlib.Path(home) / "projects"
    decisions = []
    if proj_root.is_dir():
        for pdir in sorted(proj_root.iterdir()):
            if not pdir.is_dir():
                continue
            try:
                project = lib.load_project(home, pdir.name)
            except Exception:
                continue
            if project.get("status") != "active":
                continue
            try:
                state = lib.approval_state(pdir)
            except Exception:
                continue
            active = state.get("active")
            if not active or active.get("status") != "asked":
                continue
            covered = list(active.get("tasks") or [])
            if not covered:
                continue
            risks = []
            for tid in covered:
                try:
                    task = lib.read_task(pdir, tid)
                    risks.append(str(task.get("risk_level") or "medium"))
                except Exception:
                    risks.append("medium")
            decision, why = _decide_approval(policy, active.get("summary") or "", risks)
            row = {"project": pdir.name, "approval_id": active.get("approval_id"),
                   "tasks": covered, "risk_levels": risks,
                   "decision": decision, "reason": why}
            if decision and not dry_run:
                ctx.project_id = pdir.name
                note = "自动决策（%s）：%s" % (why, (active.get("summary") or "")[:200])
                ans = argparse.Namespace(task=covered[0], decision=decision,
                                         by="user:auto", note=note, relay=True)
                try:
                    cmd_answer(ans, ctx)
                    row["applied"] = True
                except Exception as exc:  # 单项目失败不阻断其它项目
                    row["applied"] = False
                    row["error"] = str(exc)
            decisions.append(row)
    applied = [row for row in decisions if row.get("applied")]
    lines = ["auto-decide: %d 个待审批，%d 个已自动决策%s"
             % (len(decisions), len(applied), "（dry-run 未落账）" if dry_run else "")]
    for row in decisions:
        lines.append("  %s %s -> %s（%s）%s"
                     % (row["project"], row["approval_id"], row["decision"] or "留给人类",
                        row["reason"], "" if not row.get("error") else " ERR:" + row["error"]))
    return lib.Result("approval.auto-decide", None,
                      {"dry_run": dry_run, "decisions": decisions}, lines)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def add_subcommands(subparsers, top):
    ask = lib.add_subcommand(subparsers, "ask",
                             "register the project's single user question "
                             "(idempotent, merges --also tasks)")
    ask.add_argument("--task", required=True,
                     help="main task id (must be needs_approval; the record "
                          "file is approvals/<task>.json)")
    ask.add_argument("--also", metavar="T-008,T-009",
                     help="comma-separated further needs_approval tasks merged "
                          "into the SAME user question")
    ask.add_argument("--summary",
                     help="question text shown to the user (what to check, what "
                          "approval does, what rejection means)")
    ask.add_argument("--ttl", type=int,
                     default=lib.APPROVAL_DEFAULT_TTL_SECONDS,
                     help="seconds until the question expires (default 1800; "
                          "0 = already expired, useful for tests)")
    ask.set_defaults(handler=cmd_ask)

    status = lib.add_subcommand(subparsers, "status",
                                "show approval requests, the active question "
                                "and every needs_approval task")
    status.add_argument("--task", help="only records covering this task")
    status.set_defaults(handler=cmd_status)

    answer = lib.add_subcommand(subparsers, "answer",
                                "record the user's answer once (CAS; idempotent "
                                "rejection of repeated answers)")
    answer.add_argument("--task", required=True,
                        help="any task covered by the request (usually the main "
                             "task)")
    answer.add_argument("--decision", required=True,
                        choices=list(lib.APPROVAL_DECISIONS),
                        help="approve = every covered task needs_approval->ready; "
                             "reject = needs_approval->cancelled")
    answer.add_argument("--by", required=True, metavar="USER",
                        help="human identity, e.g. \"user:jack\"")
    answer.add_argument("--note", help="answer note recorded on approval + tasks")
    answer.add_argument("--relay", action="store_true",
                        help="the user answered in another client: declare it "
                             "explicitly instead of failing the ownership check")
    answer.set_defaults(handler=cmd_answer)

    cancel = lib.add_subcommand(subparsers, "cancel",
                                "requester withdraws the question (tasks stay "
                                "needs_approval; releases the single slot)")
    cancel.add_argument("--task", required=True)
    cancel.add_argument("--reason", required=True)
    cancel.set_defaults(handler=cmd_cancel)

    auto = lib.add_subcommand(subparsers, "auto-decide",
                              "按 defaults.approval 策略自动决策待审批（dry-run/低风险"
                              "自动批准；高风险非 dry-run 留给人类）")
    auto.add_argument("--dry-run", action="store_true",
                      help="只报告会怎么决策，不改状态")
    auto.set_defaults(handler=cmd_auto_decide)


def _handler(args, ctx):
    handler = getattr(args, "handler", None)
    if handler is None:
        raise lib.SwarmError(
            "USAGE",
            "a subcommand is required: ask|status|answer|cancel",
            lib.EXIT_USAGE)
    return handler(args, ctx)


def main(argv=None):
    return lib.run("approval", __doc__, add_subcommands, _handler, argv)


if __name__ == "__main__":
    sys.exit(main())
