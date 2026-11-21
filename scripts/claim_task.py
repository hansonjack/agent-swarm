#!/usr/bin/env python3
"""Atomic task claims: claim, takeover, renew, release, start, status, available.

Commands
--------
claim      --task T [--lease N] [--takeover]
takeover   --task T --reason TEXT
renew      --task T [--lease N] [--fencing-token TOKEN]
release    --task T --reason TEXT [--fencing-token TOKEN]
start      --task T [--reason TEXT] [--fencing-token TOKEN]
status     --task T
available  [--limit N]
"""

from __future__ import annotations

import copy
import json
import pathlib
import sys

import swarmlib as lib
import election as election_mod


# --------------------------------------------------------------------------- #
# Claim helpers
# --------------------------------------------------------------------------- #

def _read_live_claim(pdir, task_id):
    path = lib.claim_path(pdir, task_id)
    if not path.is_file():
        return None
    return lib.read_json(path)


def _read_checkpoint_file(path):
    """v1.14: read a checkpoint JSON document for ``renew --checkpoint-file``."""
    target = pathlib.Path(path)
    if str(path) == "-":
        text = sys.stdin.read()
    elif target.is_file():
        text = target.read_text(encoding="utf-8-sig")
    else:
        raise lib.SwarmError("USAGE",
                             "checkpoint file not found: %s" % target,
                             lib.EXIT_USAGE)
    try:
        doc = json.loads(text)
    except ValueError as error:
        raise lib.SwarmError("USAGE",
                             "checkpoint file is not valid JSON: %s" % error,
                             lib.EXIT_USAGE)
    if not isinstance(doc, dict):
        raise lib.SwarmError("USAGE", "checkpoint file must contain an object",
                             lib.EXIT_USAGE)
    return doc


def _fencing_token(args):
    return getattr(args, "fencing_token", None)


def _require_live_claim(pdir, task_id, agent_id, token=None,
                        allow_expired=False):
    """Fencing + ownership + lease check shared by renew/release/start."""
    claim = _read_live_claim(pdir, task_id)
    if claim is None:
        raise lib.SwarmError(
            "LEASE_LOST",
            "%s has no live claim" % task_id,
            lib.EXIT_CONFLICT, {"task_id": task_id})
    if token and claim.get("fencing_token") != token:
        raise lib.SwarmError(
            "LEASE_LOST",
            "fencing token mismatch for %s (presented %r, live %r)"
            % (task_id, token, claim.get("fencing_token")),
            lib.EXIT_CONFLICT,
            {"task_id": task_id, "presented": token,
             "live": claim.get("fencing_token")})
    if claim.get("agent_id") != agent_id:
        raise lib.SwarmError(
            "LEASE_LOST",
            "%s is held by %s, not %s" % (task_id, claim.get("agent_id"),
                                          agent_id),
            lib.EXIT_CONFLICT,
            {"task_id": task_id, "holder": claim.get("agent_id"),
             "actor": agent_id})
    if lib.claim_is_expired(claim) and not allow_expired:
        raise lib.SwarmError(
            "LEASE_EXPIRED",
            "the claim on %s expired at %s; take it over with "
            "claim_task.py takeover --task %s --reason ..."
            % (task_id, claim.get("lease_until"), task_id),
            lib.EXIT_CONFLICT,
            {"task_id": task_id, "lease_until": claim.get("lease_until")})
    return claim


def _agent_doc_or_default(pdir, project_id, agent_id, client):
    doc = lib.read_agent(pdir, agent_id)
    if doc is None:
        doc = {
            "agent_id": agent_id,
            "client": lib.normalize_client(client),
            "capabilities": [],
            "max_concurrency": 1,
            "current_tasks": [],
        }
    return doc


def _deps_and_approval(pdir, task, project, tasks_by_id,
                       allow_unapproved=False):
    ok, problems = lib.task_deps_satisfied(pdir, task, tasks_by_id)
    if not ok:
        failed = [item for item in problems if item["code"] == "DEP_FAILED"]
        if failed:
            raise lib.SwarmError(
                "DEP_FAILED",
                "%s depends on failed task(s): %s"
                % (task.get("task_id"),
                   ", ".join(item["task_id"] for item in failed)),
                lib.EXIT_USAGE, {"problems": problems})
        raise lib.SwarmError(
            "DEP_UNSATISFIED",
            "%s has unsatisfied dependencies: %s"
            % (task.get("task_id"),
               ", ".join("%s=%s" % (item["task_id"], item["detail"])
                         for item in problems)),
            lib.EXIT_USAGE, {"problems": problems})
    policy = project.get("policy") or {}
    if (not allow_unapproved
            and task.get("risk_level") == "high"
            and policy.get("require_verification", True)):
        approval = task.get("approval") or {}
        if not approval.get("approved_by"):
            raise lib.SwarmError(
                "APPROVAL_REQUIRED",
                "%s is risk_level high and has no recorded approval"
                % task.get("task_id"),
                lib.EXIT_POLICY,
                {"task_id": task.get("task_id")})


def _preconditions(pdir, task, project, tasks_by_id, takeover):
    task_id = task.get("task_id")
    status = task.get("status")
    if takeover:
        if status not in ("claimed", "in_progress", "needs_approval"):
            raise lib.SwarmError(
                "LEASE_LOST",
                "%s is %r; there is no expired claim to take over"
                % (task_id, status),
                lib.EXIT_CONFLICT, {"task_id": task_id, "status": status})
    else:
        # v1.5: approval/human-review gate tasks are atomic work packages too,
        # so they can be claimed (the claimant becomes the only agent allowed to
        # ask the user). The status stays needs_approval until approved.
        if status not in lib.CLAIMABLE_TASK_STATUSES:
            raise lib.SwarmError(
                "ILLEGAL_TRANSITION",
                "task %s is %r; only ready/needs_approval tasks can be claimed"
                % (task_id, status),
                lib.EXIT_USAGE, {"task_id": task_id, "status": status})
    _deps_and_approval(pdir, task, project, tasks_by_id,
                       allow_unapproved=(status == "needs_approval"))


def _build_claim(task_id, project_id, claim_seq, agent, client, session_id,
                 lease_seconds, agent_name="", takeover_of=None):
    now = lib.now_utc()
    token = lib.new_fencing_token(claim_seq)
    ts = lib.ts_str(now)
    return {
        "task_id": task_id,
        "project_id": project_id,
        "claim_seq": claim_seq,
        "agent_id": agent,
        "agent_name": agent_name or agent,
        "client": lib.normalize_client(client),
        "session_id": session_id or "",
        "claimed_at": ts,
        "lease_until": lib.ts_add(ts, lease_seconds),
        "renewed_at": ts,
        "fencing_token": token,
        "status": "active",
        "takeover_of": takeover_of,
        "release_reason": None,
        "version": 1,
    }


def _concurrency_check(pdir, agent_id, task_id):
    doc = lib.read_agent(pdir, agent_id)
    if doc is None:
        return
    if task_id in (doc.get("current_tasks") or []):
        return
    # P1-13.8: a takeover/verify elsewhere may have retired one of this
    # agent's claims without it noticing; heal before enforcing the budget so
    # stale bookkeeping can never deadlock the agent at max_concurrency.
    if lib.reconcile_agent_tasks(pdir, agent_id):
        doc = lib.read_agent(pdir, agent_id)
        if task_id in (doc.get("current_tasks") or []):
            return
    max_concurrency = max(int(doc.get("max_concurrency") or 1), 1)
    if len(doc.get("current_tasks") or []) >= max_concurrency:
        raise lib.SwarmError(
            "BUDGET_EXCEEDED",
            "agent %s already holds %d task(s) (max_concurrency %d)"
            % (agent_id, len(doc.get("current_tasks") or []), max_concurrency),
            lib.EXIT_POLICY,
            {"agent_id": agent_id, "max_concurrency": max_concurrency,
             "current_tasks": doc.get("current_tasks")})


def _reserve_agent_capacity(pdir, agent_id, task_id):
    """P0-2 (audit): check + record the concurrency slot inside the lock.

    Must be called while holding the project lock (the serialization point for
    claim bookkeeping), otherwise two concurrent claims by the same agent can
    both pass ``_concurrency_check`` and exceed ``max_concurrency``.

    Returns True when ``task_id`` was appended to ``current_tasks`` (the caller
    must roll it back if a later step fails), False when the slot was already
    recorded or the agent document does not exist.
    """
    doc = lib.read_agent(pdir, agent_id)
    if doc is None:
        return False
    current = list(doc.get("current_tasks") or [])
    if task_id in current:
        return False
    max_concurrency = max(int(doc.get("max_concurrency") or 1), 1)
    if len(current) >= max_concurrency:
        raise lib.SwarmError(
            "BUDGET_EXCEEDED",
            "agent %s already holds %d task(s) (max_concurrency %d)"
            % (agent_id, len(current), max_concurrency),
            lib.EXIT_POLICY,
            {"agent_id": agent_id, "max_concurrency": max_concurrency,
             "current_tasks": current})
    lib.update_agent_tasks(pdir, agent_id, add=task_id)
    return True


def _holder_last_seen(pdir, live):
    holder_doc = lib.read_agent(pdir, live.get("agent_id") or "")
    return (holder_doc or {}).get("last_seen")


def _holder_alive_after_expiry(pdir, live):
    """P1-13.8 guard: did the old holder heartbeat after its lease expired?

    ``last_seen`` newer than ``lease_until`` means the holder was demonstrably
    alive while its claim lay expired — it is slow/heads-down, not dead.
    Taking over from it duplicates work (the exact P1-13.8 incident), so the
    taker must confirm with ``--force`` and own the reason.
    """
    holder_doc = lib.read_agent(pdir, live.get("agent_id") or "")
    if holder_doc is None:
        return False
    try:
        return (lib.parse_ts(holder_doc.get("last_seen"))
                > lib.parse_ts(live.get("lease_until")))
    except ValueError:
        return False


def _claim_task(pdir, project, task_id, agent, client, session_id, config,
                lease_seconds, takeover=False, force=False):
    """Core atomic claim/takeover. Returns ``(claim, task)``."""
    # v1.2: also guards the internal callers (discover_project enter / retries).
    lib.ensure_project_writable(project, pdir,
                                "takeover" if takeover else "claim")
    tasks_by_id = lib.read_profile_tasks(lib.all_tasks(pdir))
    task = tasks_by_id.get(task_id)
    if task is None:
        raise lib.SwarmError("TASK_NOT_FOUND", "task %r not found" % task_id,
                             lib.EXIT_NOT_FOUND, {"task_id": task_id})
    if task.get("status") == "needs_approval":
        target = election_mod.planner_client(project, pdir, config)
        if target and lib.normalize_client(client) != target:
            if election_mod.attention_routing_active(project, pdir, config):
                raise lib.SwarmError(
                    "ATTENTION_NOT_ROUTED",
                    "human-approval gate %s must be handled by the planner client %s"
                    % (task_id, target),
                    lib.EXIT_POLICY,
                    {"task_id": task_id, "planner_client": target,
                     "client": lib.normalize_client(client)})
            election_mod.mark_attention_fallback(
                pdir, project, agent, client, session_id, config)
    # CONTRACT 6.3.2 + 11.4: a live claim always wins the conflict path, even if
    # the task status has not been flipped to 'claimed' yet by the winner.
    live = _read_live_claim(pdir, task_id)
    if live is not None:
        if not lib.claim_is_expired(live):
            raise lib.SwarmError(
                "CLAIM_TAKEN",
                "%s is held by %s until %s"
                % (task_id, live.get("agent_id"), live.get("lease_until")),
                lib.EXIT_CONFLICT,
                {"task_id": task_id, "holder": live.get("agent_id"),
                 "lease_until": live.get("lease_until"),
                 "fencing_token": live.get("fencing_token")})
        if not takeover:
            raise lib.SwarmError(
                "LEASE_EXPIRED",
                "the claim on %s expired at %s; take it over with "
                "claim_task.py takeover --task %s --reason ..."
                % (task_id, live.get("lease_until"), task_id),
                lib.EXIT_CONFLICT,
                {"task_id": task_id, "lease_until": live.get("lease_until")})
    _preconditions(pdir, task, project, tasks_by_id, takeover)
    if takeover and not force:
        live = _read_live_claim(pdir, task_id)
        if live is not None and lib.claim_is_expired(live) \
                and _holder_alive_after_expiry(pdir, live):
            raise lib.SwarmError(
                "HOLDER_STILL_ALIVE",
                "%s lease expired at %s but holder %s was still heartbeating "
                "after that (last_seen %s); it is working, not dead. Confirm "
                "with --force and state why the takeover cannot wait, or wait "
                "for the holder to release/complete"
                % (task_id, live.get("lease_until"), live.get("agent_id"),
                   _holder_last_seen(pdir, live)),
                lib.EXIT_CONFLICT,
                {"task_id": task_id, "holder": live.get("agent_id"),
                 "lease_until": live.get("lease_until"),
                 "holder_last_seen": _holder_last_seen(pdir, live)})
    _concurrency_check(pdir, agent, task_id)

    created_claim = False
    reserved = False
    claim = None
    try:
        claim_seq = None
        with lib.lock(pdir, "project", timeout=lib.lock_timeout_of(config),
                      stale_seconds=lib.stale_lock_of(config)):
            # F-03: the writability/deadline pre-checks above run outside the
            # lock. Re-read PROJECT.json under it so `update --status
            # completed|archived` (same project lock) cannot commit between the
            # pre-check and the claim publication.
            fresh_project = lib.read_json(lib.project_json_path(pdir))
            lib.ensure_project_writable(
                fresh_project, pdir, "takeover" if takeover else "claim")
            lib.require_deadline_allows_claim(fresh_project)
            claim_seq = lib.next_claim_seq(pdir, task_id)
            if takeover:
                live = _read_live_claim(pdir, task_id)
                if live is None:
                    raise lib.SwarmError(
                        "LEASE_LOST",
                        "%s has no live claim to take over" % task_id,
                        lib.EXIT_CONFLICT, {"task_id": task_id})
                if not lib.claim_is_expired(live):
                    raise lib.SwarmError(
                        "CLAIM_TAKEN",
                        "%s is still held by %s until %s"
                        % (task_id, live.get("agent_id"),
                           live.get("lease_until")),
                        lib.EXIT_CONFLICT,
                        {"task_id": task_id, "holder": live.get("agent_id"),
                         "lease_until": live.get("lease_until")})
                claim_seq = int(live.get("claim_seq") or claim_seq) + 1
            else:
                claim = _build_claim(task_id, project["project_id"], claim_seq,
                                     agent, client, session_id, lease_seconds,
                                     agent_name=agent)
                try:
                    lib.create_json_exclusive(lib.claim_path(pdir, task_id),
                                              claim)
                    created_claim = True
                except FileExistsError:
                    live = _read_live_claim(pdir, task_id)
                    if live is not None and not lib.claim_is_expired(live):
                        raise lib.SwarmError(
                            "CLAIM_TAKEN",
                            "%s is held by %s until %s"
                            % (task_id, live.get("agent_id"),
                               live.get("lease_until")),
                            lib.EXIT_CONFLICT,
                            {"task_id": task_id,
                             "holder": live.get("agent_id"),
                             "lease_until": live.get("lease_until"),
                             "fencing_token": live.get("fencing_token")})
                    raise lib.SwarmError(
                        "LEASE_EXPIRED",
                        "the claim on %s expired; use --takeover to take it over"
                        % task_id,
                        lib.EXIT_CONFLICT,
                        {"task_id": task_id,
                         "lease_until": (live or {}).get("lease_until")})
            # P0-2 (audit): the authoritative capacity check + current_tasks
            # append happen inside the project lock, so same-agent concurrent
            # claims are serialized and cannot exceed max_concurrency.
            reserved = _reserve_agent_capacity(pdir, agent, task_id)

        with lib.lock(pdir, "task-{}".format(task_id),
                      timeout=lib.lock_timeout_of(config),
                      stale_seconds=lib.stale_lock_of(config)):
            current = lib.read_task(pdir, task_id)
            tasks_by_id = lib.read_profile_tasks(lib.all_tasks(pdir))
            _preconditions(pdir, current, project, tasks_by_id, takeover)
            if takeover:
                live = _read_live_claim(pdir, task_id)
                if live is None:
                    raise lib.SwarmError(
                        "LEASE_LOST",
                        "%s lost its live claim during takeover" % task_id,
                        lib.EXIT_CONFLICT, {"task_id": task_id})
                if not lib.claim_is_expired(live):
                    raise lib.SwarmError(
                        "CLAIM_TAKEN",
                        "%s is still held by %s" % (task_id, live.get("agent_id")),
                        lib.EXIT_CONFLICT,
                        {"task_id": task_id, "holder": live.get("agent_id")})
                if not force and _holder_alive_after_expiry(pdir, live):
                    raise lib.SwarmError(
                        "HOLDER_STILL_ALIVE",
                        "%s lease expired at %s but holder %s was still "
                        "heartbeating after that (last_seen %s); it is "
                        "working, not dead. Confirm with --force and state "
                        "why the takeover cannot wait"
                        % (task_id, live.get("lease_until"),
                           live.get("agent_id"),
                           _holder_last_seen(pdir, live)),
                        lib.EXIT_CONFLICT,
                        {"task_id": task_id, "holder": live.get("agent_id"),
                         "lease_until": live.get("lease_until"),
                         "holder_last_seen": _holder_last_seen(pdir, live)})
                old_token = live.get("fencing_token")
                lib.archive_claim(pdir, live, "expired")
                lib.claim_path(pdir, task_id).unlink()
                # P1-13.8: retire the old holder's concurrency slot. Without
                # this the stale entry sits in current_tasks forever (the old
                # holder's own release/renew fails with LEASE_LOST before it
                # can clean up) and can deadlock the agent at
                # max_concurrency.
                old_holder = live.get("agent_id")
                if old_holder and old_holder != agent:
                    try:
                        lib.update_agent_tasks(pdir, old_holder,
                                               remove=task_id)
                    except Exception:
                        # best-effort; reconcile on the old holder's next
                        # heartbeat/claim heals the leftover entry
                        pass
                claim = _build_claim(
                    task_id, project["project_id"],
                    int(live.get("claim_seq") or 0) + 1, agent, client,
                    session_id, lease_seconds, agent_name=agent,
                    takeover_of=old_token)
                try:
                    lib.create_json_exclusive(lib.claim_path(pdir, task_id),
                                              claim)
                    created_claim = True
                except FileExistsError:
                    raise lib.SwarmError(
                        "CLAIM_TAKEN",
                        "another agent took over %s first" % task_id,
                        lib.EXIT_CONFLICT, {"task_id": task_id})
            merged = copy.deepcopy(current)
            # v1.5: claiming an approval gate keeps needs_approval; the claim
            # (not a transition) records who owns the user question.
            if current.get("status") != "needs_approval":
                merged["status"] = "claimed"
            merged["claim"] = lib.claim_ref(claim)
            written = lib.write_json_versioned(
                lib.task_path(pdir, task_id), merged, current.get("version"))
        return claim, written
    except Exception:
        if reserved:
            try:
                lib.update_agent_tasks(pdir, agent, remove=task_id)
            except Exception:
                pass
        if created_claim and claim is not None:
            path = lib.claim_path(pdir, task_id)
            if path.is_file():
                try:
                    on_disk = lib.read_json(path)
                    if on_disk.get("fencing_token") == claim.get("fencing_token"):
                        path.unlink()
                except Exception:
                    pass
        raise


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #

def cmd_transfer_gate(args, ctx):
    """v1.12: planner takes over a human-approval gate from a stale/non-planner holder."""
    agent = ctx.require_agent()
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    config = ctx.config
    task_id = args.task
    lib.ensure_project_writable(project, pdir, "transfer-gate")
    task = lib.read_task(pdir, task_id)
    if task.get("status") != "needs_approval":
        raise lib.SwarmError("ILLEGAL_TRANSITION",
                             "%s is %r; transfer-gate requires needs_approval"
                             % (task_id, task.get("status")),
                             lib.EXIT_USAGE)
    target = election_mod.planner_client(project, pdir, config)
    if not target or ctx.client != target:
        raise lib.SwarmError(
            "ATTENTION_NOT_ROUTED",
            "only the planner client %s may take over an approval gate"
            % (target or "unknown"),
            lib.EXIT_POLICY,
            {"task_id": task_id, "planner_client": target,
             "client": ctx.client})
    path = lib.claim_path(pdir, task_id)
    old_holder = None
    if path.is_file():
        with lib.lock(pdir, "project", timeout=lib.lock_timeout_of(config),
                      stale_seconds=lib.stale_lock_of(config)):
            current = lib.read_json(path)
            if current and not lib.claim_is_expired(current):
                old_holder = current.get("agent_id")
                expired = copy.deepcopy(current)
                expired["lease_until"] = lib.ts_str()
                expired["released_at"] = lib.ts_str()
                expired["release_reason"] = "attention_transfer"
                expired["version"] = int(current.get("version") or 0) + 1
                lib.write_json_versioned(path, expired, current.get("version"))
    lease = int(args.lease or (project.get("policy") or {}).get(
        "lease_seconds") or lib.config_get(config, "defaults.lease_seconds", 1800))
    claim, _task = _claim_task(pdir, project, task_id, agent, ctx.client,
                               ctx.session_id, config, lease, takeover=True,
                               force=True)
    lib.emit_event(pdir, project["project_id"], agent, ctx.client, ctx.session_id,
                   "attention.transferred",
                   "approval gate %s transferred to planner client %s"
                   % (task_id, target),
                   task_id=task_id,
                   details={"from_agent": old_holder, "to_agent": agent,
                            "planner_client": target, "reason": args.reason},
                   config=config)
    data = {"claim": claim, "task_id": task_id, "task_status": _task.get("status"),
            "from_agent": old_holder, "to_agent": agent}
    return lib.Result("claim_task.transfer_gate", project["project_id"], data,
                      ["transferred %s to %s" % (task_id, agent)])


def cmd_claim(args, ctx):
    agent = ctx.require_agent()
    project = ctx.load_project_doc()
    lib.require_not_aborted(project, "claim")
    pdir = ctx.pdir()
    config = ctx.config
    takeover = bool(getattr(args, "takeover", False))
    force = bool(getattr(args, "force", False))
    # v1.2: completed projects are read-only; release/handoff stay allowed.
    lib.ensure_project_writable(project, pdir,
                                "takeover" if takeover else "claim")
    # A19: final/expired deadline tiers refuse new claims (takeover included,
    # because cmd_takeover funnels through here). No deadline -> no change.
    lib.require_deadline_allows_claim(project)
    task_id = args.task
    # v1.12 attention routing: a human-approval gate may only be claimed by
    # the planner client (created_by while no election exists/only one client).
    try:
        gate_task = lib.read_task(pdir, task_id)
    except lib.SwarmError:
        gate_task = None
    if isinstance(gate_task, dict) and gate_task.get("status") == "needs_approval":
        target = election_mod.planner_client(project, pdir, config)
        if (target and ctx.client != target
                and election_mod.attention_routing_active(project, pdir, config)):
            raise lib.SwarmError(
                "ATTENTION_NOT_ROUTED",
                "human-approval gate %s must be handled by the planner client %s"
                % (task_id, target),
                lib.EXIT_POLICY,
                {"task_id": task_id, "planner_client": target,
                 "client": ctx.client})
    lib.ensure_agent(pdir, project["project_id"], agent, ctx.client,
                     session_id=ctx.session_id, config=config)
    default_lease = int((project.get("policy") or {}).get(
        "lease_seconds") or lib.config_get(config, "defaults.lease_seconds", 1800))
    lease = int(args.lease or default_lease)
    if lease <= 0:
        raise lib.SwarmError("USAGE", "--lease must be a positive integer",
                             lib.EXIT_USAGE)
    claim, task = _claim_task(pdir, project, task_id, agent, ctx.client,
                              ctx.session_id, config, lease, takeover=takeover,
                              force=force)
    # P0-2 (audit): _claim_task already recorded current_tasks inside the
    # project lock; do not update the agent doc again outside the critical
    # section (that was the racy path).
    event_type = "task.taken_over" if takeover else "task.claimed"
    details = {"fencing_token": claim["fencing_token"],
               "lease_until": claim["lease_until"],
               "claim_seq": claim["claim_seq"]}
    if takeover:
        details["takeover_of"] = claim.get("takeover_of")
        details["reason"] = getattr(args, "reason", "") or ""
    lib.emit_event(pdir, project["project_id"], agent, ctx.client, ctx.session_id,
                   event_type,
                   "%s %s for %ss (fencing %s)"
                   % ("took over" if takeover else "claimed", task_id, lease,
                      claim["fencing_token"]),
                   task_id=task_id, details=details, config=config)
    data = {"claim": claim, "task_status": task.get("status"),
            "task_id": task_id, "lease_seconds": lease}
    lines = ["%s %s until %s (fencing %s)"
             % ("took over" if takeover else "claimed", task_id,
                claim["lease_until"], claim["fencing_token"])]
    return lib.Result("claim_task." + ("takeover" if takeover else "claim"),
                      project["project_id"], data, lines)


def cmd_takeover(args, ctx):
    args.takeover = True
    args.lease = getattr(args, "lease", None)
    result = cmd_claim(args, ctx)
    result.command = "claim_task.takeover"
    return result


def renew_claim(pdir, project, agent, client, session_id, task_id, lease,
                config, token=None):
    """Manual renew: v1.13.8 shared core in swarmlib (also drives the
    liveness auto-renew), plus the completed-project read-only guard."""
    lib.ensure_project_writable(project, pdir, "renew")
    return lib.renew_live_claim(pdir, project["project_id"], agent, client,
                                session_id, task_id, lease, config,
                                token=token)


def cmd_renew(args, ctx):
    agent = ctx.require_agent()
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    config = ctx.config
    task_id = args.task
    token = _fencing_token(args)
    default_lease = int((project.get("policy") or {}).get(
        "lease_seconds") or lib.config_get(config, "defaults.lease_seconds", 1800))
    lease = int(args.lease or default_lease)
    if lease <= 0:
        raise lib.SwarmError("USAGE", "--lease must be a positive integer",
                             lib.EXIT_USAGE)
    checkpoint_doc = None
    checkpoint_file = getattr(args, "checkpoint_file", None)
    if checkpoint_file:
        checkpoint_doc = _read_checkpoint_file(checkpoint_file)
    lib.ensure_project_writable(project, pdir, "renew")
    renewed = lib.renew_with_checkpoint(
        pdir, project, agent, ctx.client, ctx.session_id, task_id, lease,
        config, token=token, checkpoint_doc=checkpoint_doc)
    written_claim = renewed["claim"]
    data = {"claim": written_claim, "task_id": task_id,
            "lease_seconds": lease,
            "checkpoint_missing": renewed["checkpoint_missing"],
            "checkpoint_misses": renewed["misses"]}
    if renewed.get("checkpoint"):
        data["checkpoint_seq"] = renewed["checkpoint"].get("seq")
    lines = ["renewed %s until %s" % (task_id, written_claim["lease_until"])]
    if renewed["checkpoint_missing"]:
        lines.append("WARNING: no checkpoint recorded (%d consecutive); "
                     "pass --checkpoint-file" % renewed["misses"])
    return lib.Result("claim_task.renew", project["project_id"], data, lines)


def cmd_release(args, ctx):
    agent = ctx.require_agent()
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    config = ctx.config
    lib.ensure_project_active(project, pdir)
    task_id = args.task
    reason = args.reason or ""
    if not reason:
        raise lib.SwarmError("USAGE", "--reason is required", lib.EXIT_USAGE)
    token = _fencing_token(args)
    with lib.lock(pdir, "task-{}".format(task_id),
                  timeout=lib.lock_timeout_of(config),
                  stale_seconds=lib.stale_lock_of(config)):
        claim = _require_live_claim(pdir, task_id, agent, token)
        current = lib.read_task(pdir, task_id)
        if current.get("status") not in ("claimed", "in_progress", "needs_approval"):
            raise lib.SwarmError(
                "ILLEGAL_TRANSITION",
                "cannot release %s while it is %r"
                % (task_id, current.get("status")),
                lib.EXIT_USAGE,
                {"task_id": task_id, "status": current.get("status")})
        claim = copy.deepcopy(claim)
        claim["release_reason"] = reason
        lib.archive_claim(pdir, claim, "released")
        lib.claim_path(pdir, task_id).unlink()
        merged = copy.deepcopy(current)
        # v1.5: releasing a gate task restores its pre-claim status.
        merged["status"] = ("needs_approval"
                            if current.get("status") == "needs_approval"
                            else "ready")
        merged["claim"] = None
        lib.write_json_versioned(lib.task_path(pdir, task_id), merged,
                                 current.get("version"))
    lib.update_agent_tasks(pdir, agent, remove=task_id)
    lib.emit_event(pdir, project["project_id"], agent, ctx.client, ctx.session_id,
                   "task.released",
                   "released %s: %s" % (task_id, reason),
                   task_id=task_id,
                   details={"reason": reason,
                            "fencing_token": claim["fencing_token"]},
                   config=config)
    data = {"task_id": task_id, "from": current.get("status"),
            "to": ("needs_approval" if current.get("status") == "needs_approval"
                   else "ready"), "reason": reason}
    lines = ["released %s -> %s"
             % (task_id, "needs_approval"
                if current.get("status") == "needs_approval" else "ready")]
    return lib.Result("claim_task.release", project["project_id"], data, lines)


def cmd_drop(args, ctx):
    """v1.10 ``dropped`` report semantics (borrowed from dsh-superagent).

    The holder investigated and there is nothing for anyone to do: the request
    does not reproduce, it duplicates finished work, or the board already
    covers it. dsh-superagent ends such a ticket *silently* — no delivery, no
    user message — and lets a person's later message reopen it. The swarm
    equivalent: the claim retires, the task ends as ``dropped`` with the
    reason recorded in ``notes`` and a ``task.dropped`` event, and any peer
    who disagrees reopens it with ``validate_task.py transition --to ready``.
    Holder-only and fencing-checked, exactly like release: an agent that did
    not hold the task must not decide that its work is unnecessary.
    """
    agent = ctx.require_agent()
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    config = ctx.config
    lib.ensure_project_writable(project, pdir, "drop")
    task_id = args.task
    reason = (args.reason or "").strip()
    if not reason:
        raise lib.SwarmError("USAGE", "--reason is required", lib.EXIT_USAGE)
    token = _fencing_token(args)
    with lib.lock(pdir, "task-{}".format(task_id),
                  timeout=lib.lock_timeout_of(config),
                  stale_seconds=lib.stale_lock_of(config)):
        claim = _require_live_claim(pdir, task_id, agent, token)
        current = lib.read_task(pdir, task_id)
        if current.get("status") not in ("claimed", "in_progress"):
            raise lib.SwarmError(
                "ILLEGAL_TRANSITION",
                "cannot drop %s while it is %r (drop reports that there is "
                "nothing to do; use release for anything else)"
                % (task_id, current.get("status")),
                lib.EXIT_USAGE,
                {"task_id": task_id, "status": current.get("status")})
        claim = copy.deepcopy(claim)
        claim["release_reason"] = "dropped: %s" % reason
        lib.archive_claim(pdir, claim, "released")
        lib.claim_path(pdir, task_id).unlink()
        merged = copy.deepcopy(current)
        merged["status"] = "dropped"
        merged["claim"] = None
        note = "dropped by %s: %s" % (agent, reason)
        merged["notes"] = (("%s\n%s" % (merged.get("notes") or "", note)).strip())
        lib.write_json_versioned(lib.task_path(pdir, task_id), merged,
                                 current.get("version"))
    lib.update_agent_tasks(pdir, agent, remove=task_id)
    lib.emit_event(pdir, project["project_id"], agent, ctx.client,
                   ctx.session_id, "task.dropped",
                   "dropped %s: %s" % (task_id, reason),
                   task_id=task_id,
                   details={"reason": reason,
                            "fencing_token": claim["fencing_token"],
                            "reopen": "validate_task.py transition --task %s "
                                      "--to ready --reason <why>" % task_id},
                   config=config)
    data = {"task_id": task_id, "from": current.get("status"), "to": "dropped",
            "reason": reason}
    lines = ["dropped %s (nothing to do; reopen with transition --to ready)"
             % task_id]
    return lib.Result("claim_task.drop", project["project_id"], data, lines)


def cmd_start(args, ctx):
    """Amendment A2: holder-only claimed -> in_progress."""
    agent = ctx.require_agent()
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    config = ctx.config
    # v1.2: completed projects are read-only (release/handoff still allowed).
    lib.ensure_project_writable(project, pdir, "start")
    # A19: no new work starts in the final/expired tier; release still works.
    lib.require_deadline_allows_claim(project)
    task_id = args.task
    token = _fencing_token(args)
    reason = getattr(args, "reason", None) or ""
    with lib.lock(pdir, "task-{}".format(task_id),
                  timeout=lib.lock_timeout_of(config),
                  stale_seconds=lib.stale_lock_of(config)):
        claim = _require_live_claim(pdir, task_id, agent, token)
        current = lib.read_task(pdir, task_id)
        # v1.5: a gate task keeps needs_approval while claimed; once approved it
        # becomes ready with the claim still embedded, so start accepts both.
        if current.get("status") not in ("claimed", "ready"):
            raise lib.SwarmError(
                "ILLEGAL_TRANSITION",
                "claim_task.py start requires status claimed (or ready after a "
                "gate approval), %s is %r"
                % (task_id, current.get("status")),
                lib.EXIT_USAGE,
                {"task_id": task_id, "status": current.get("status")})
        # F12: use the same refined chain-wording detector as validate_task
        # create/update/lint, so a task accepted at creation is not blocked at
        # start (and vice versa) by different wording heuristics.
        try:
            from validate_task import task_atomicity_problems
        except ImportError:  # pragma: no cover - unusual import layout
            task_atomicity_problems = lib.task_atomicity_problems
        atomicity = task_atomicity_problems(current)
        non_atomic_override = None
        if atomicity and not getattr(args, "allow_non_atomic", False):
            raise lib.SwarmError(
                "TASK_NOT_ATOMIC",
                "task %s is not atomic: %s; split it before starting "
                "(validate_task.py split --task %s --file children.json)"
                % (task_id, "; ".join(atomicity[:3]), task_id),
                lib.EXIT_USAGE,
                {"task_id": task_id, "problems": atomicity})
        if atomicity:
            # F13: --allow-non-atomic is a policy bypass, so it is audited like
            # the create/update overrides: a written reason in task.notes and in
            # the start event. No silent bypass.
            non_atomic_override = (getattr(args, "reason", None) or "").strip()
            if not non_atomic_override:
                raise lib.SwarmError(
                    "USAGE",
                    "--reason is required when --allow-non-atomic is used",
                    lib.EXIT_USAGE,
                    {"task_id": task_id, "problems": atomicity})
        embedded = current.get("claim") or {}
        if embedded.get("fencing_token") != claim["fencing_token"]:
            raise lib.SwarmError(
                "LEASE_LOST",
                "task claim fencing token does not match the live claim",
                lib.EXIT_CONFLICT, {"task_id": task_id})
        merged = copy.deepcopy(current)
        merged["status"] = "in_progress"
        if non_atomic_override is not None:
            merged["notes"] = ((merged.get("notes") or "").rstrip()
                               + "\nnon-atomic override (start): "
                               + non_atomic_override).strip()
        lib.write_json_versioned(lib.task_path(pdir, task_id), merged,
                                 current.get("version"))
    lib.update_agent_tasks(pdir, agent)
    event_details = {"from": "claimed", "to": "in_progress",
                     "reason": reason}
    if non_atomic_override is not None:
        event_details["non_atomic_override"] = non_atomic_override
        event_details["atomicity_problems"] = atomicity
    lib.emit_event(pdir, project["project_id"], agent, ctx.client, ctx.session_id,
                   "task.updated", "%s claimed -> in_progress" % task_id,
                   task_id=task_id,
                   details=event_details,
                   config=config)
    data = {"task_id": task_id, "from": "claimed", "to": "in_progress",
            "reason": reason, "fencing_token": claim["fencing_token"],
            "atomicity": atomicity,
            "non_atomic_override": non_atomic_override}
    lines = ["%s: claimed -> in_progress" % task_id]
    if non_atomic_override is not None:
        lines.append("  warning: non-atomic override: %s" % non_atomic_override)
    return lib.Result("claim_task.start", project["project_id"], data, lines)


def cmd_status(args, ctx):
    lib.require_home(ctx.home)
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    task = lib.read_task(pdir, args.task)
    claim = _read_live_claim(pdir, args.task)
    expired = lib.claim_is_expired(claim) if claim else False
    holder = claim.get("agent_id") if claim else None
    data = {
        "task_id": args.task,
        "task_status": task.get("status"),
        "claim": claim,
        "live": claim is not None,
        "expired": expired,
        "holder": holder,
    }
    if claim is None:
        lines = ["%s: %s, no live claim" % (args.task, task.get("status"))]
    else:
        lines = ["%s: %s, held by %s until %s%s"
                 % (args.task, task.get("status"), holder,
                    claim.get("lease_until"),
                    " (EXPIRED)" if expired else "")]
    return lib.Result("claim_task.status", project["project_id"], data, lines)


def _claimable_tasks(pdir, project, agent_doc):
    tasks_by_id = lib.read_profile_tasks(lib.all_tasks(pdir))
    claimable = []
    for task in lib.all_tasks(pdir):
        if task.get("status") not in lib.CLAIMABLE_TASK_STATUSES:
            continue
        if task.get("claim") is not None:
            continue
        if lib.claim_path(pdir, task.get("task_id")).is_file():
            continue
        ok, _problems = lib.task_deps_satisfied(pdir, task, tasks_by_id)
        if not ok:
            continue
        policy = project.get("policy") or {}
        if (task.get("status") != "needs_approval"
                and task.get("risk_level") == "high"
                and policy.get("require_verification", True)
                and not (task.get("approval") or {}).get("approved_by")):
            continue
        if task.get("task_id") in (agent_doc.get("current_tasks") or []):
            continue
        claimable.append(task)
    return claimable, tasks_by_id


def cmd_available(args, ctx):
    agent = ctx.require_agent()
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    config = ctx.config
    agent_doc = _agent_doc_or_default(pdir, project["project_id"], agent,
                                      ctx.client)
    tasks, _tasks_by_id = _claimable_tasks(pdir, project, agent_doc)
    signals = lib.all_pheromone_signals(pdir)
    scored = []
    for task in tasks:
        result = lib.score_task(task, agent_doc, project, config, signals)
        scored.append({
            "task_id": task.get("task_id"),
            "title": task.get("title"),
            "type": task.get("type"),
            "priority": task.get("priority"),
            "risk_level": task.get("risk_level"),
            "estimated_cost": task.get("estimated_cost"),
            "benefit": task.get("benefit"),
            "deadline": task.get("deadline"),
            "dependencies": task.get("dependencies") or [],
            "required_capabilities": task.get("required_capabilities") or [],
            "score": result["score"],
            "final": result["final"],
            "components": result["components"],
            "pheromone_boost": result["pheromone_boost"],
            "exploration_pick": lib.is_exploration_candidate(task,
                                                             result["components"]),
        })
    scored.sort(key=lambda item: item["final"], reverse=True)
    limit = int(getattr(args, "limit", 10) or 10)
    scored = scored[: max(1, limit)]
    data = {
        "agent": {"agent_id": agent,
                  "capabilities": agent_doc.get("capabilities") or [],
                  "max_concurrency": agent_doc.get("max_concurrency"),
                  "current_tasks": agent_doc.get("current_tasks") or []},
        "tasks": scored,
        "count": len(scored),
    }
    lines = ["%s  %-8s final=%+.3f  %s"
             % (item["task_id"], item["type"], item["final"], item["title"])
             for item in scored]
    if not lines:
        lines = ["no claimable tasks"]
    return lib.Result("claim_task.available", project["project_id"], data, lines)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def add_subcommands(subparsers, top):
    claim = lib.add_subcommand(subparsers, "claim", "atomically claim a task")
    claim.add_argument("--task", required=True)
    claim.add_argument("--lease", type=int)
    claim.add_argument("--takeover", action="store_true")
    claim.set_defaults(handler=cmd_claim)

    takeover = lib.add_subcommand(subparsers, "takeover",
                                  "take over an expired claim")
    takeover.add_argument("--task", required=True)
    takeover.add_argument("--lease", type=int)
    takeover.add_argument("--reason", required=True)
    takeover.add_argument("--force", action="store_true",
                          dest="force",
                          help="v1.13.8: override HOLDER_STILL_ALIVE guard "
                               "(holder heartbeated after lease expiry)")
    takeover.set_defaults(handler=cmd_takeover)

    transfer_gate = lib.add_subcommand(
        subparsers, "transfer-gate",
        "planner client takes over a human-approval gate (v1.12)")
    transfer_gate.add_argument("--task", required=True)
    transfer_gate.add_argument("--reason", required=True)
    transfer_gate.add_argument("--lease", type=int)
    transfer_gate.set_defaults(handler=cmd_transfer_gate)

    renew = lib.add_subcommand(subparsers, "renew", "extend a live lease")
    renew.add_argument("--task", required=True)
    renew.add_argument("--lease", type=int)
    renew.add_argument("--checkpoint-file", dest="checkpoint_file",
                       help="v1.14: progress+context JSON (renew is also a "
                            "progress record); - reads stdin")
    renew.add_argument("--fencing-token", dest="fencing_token")
    renew.set_defaults(handler=cmd_renew)

    release = lib.add_subcommand(subparsers, "release", "release a live claim")
    release.add_argument("--task", required=True)
    release.add_argument("--reason", required=True)
    release.add_argument("--fencing-token", dest="fencing_token")
    release.set_defaults(handler=cmd_release)

    drop = lib.add_subcommand(subparsers, "drop",
                              "claimed/in_progress -> dropped: nothing to do "
                              "(holder only; reopen with validate_task.py "
                              "transition --to ready)")
    drop.add_argument("--task", required=True)
    drop.add_argument("--reason", required=True,
                      help="why the work needs doing by nobody (duplicated, "
                           "not reproducible, superseded on the board, ...)")
    drop.add_argument("--fencing-token", dest="fencing_token")
    drop.set_defaults(handler=cmd_drop)

    start = lib.add_subcommand(subparsers, "start",
                               "claimed -> in_progress (holder only)")
    start.add_argument("--task", required=True)
    start.add_argument("--reason")
    start.add_argument("--fencing-token", dest="fencing_token")
    start.add_argument("--allow-non-atomic", dest="allow_non_atomic",
                       action="store_true",
                       help="v1.5: start a non-atomic task (split it instead)")
    start.set_defaults(handler=cmd_start)

    status = lib.add_subcommand(subparsers, "status", "show the live claim")
    status.add_argument("--task", required=True)
    status.set_defaults(handler=cmd_status)

    available = lib.add_subcommand(subparsers, "available",
                                   "list claimable tasks with scores")
    available.add_argument("--limit", type=int, default=10)
    available.set_defaults(handler=cmd_available)


def _handler(args, ctx):
    handler = getattr(args, "handler", None)
    if handler is None:
        raise lib.SwarmError(
            "USAGE",
            "a subcommand is required: claim|takeover|renew|release|start|status|available",
            lib.EXIT_USAGE)
    return handler(args, ctx)


def main(argv=None):
    return lib.run("claim_task", __doc__, add_subcommands, _handler, argv)


if __name__ == "__main__":
    sys.exit(main())
