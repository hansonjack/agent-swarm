#!/usr/bin/env python3
"""agent-swarm handover: progress checkpoints and task yielding/resuming.

Why this exists: an Agent's compute is an LLM. When that LLM is rate limited
(429) or out of balance (402) the Agent stops mid-task, still holding the task
and its lease. Without recorded progress the next Agent restarts from zero -
re-reading the same files, re-running the same commands, re-hitting the same
traps. This CLI records structured progress/context while work happens and
moves a task back to the pool together with a resume bundle the next Agent can
act on immediately.

Subcommands
    checkpoint  record progress + context for a held task (optionally renew)
    yield       hand a held task back to the pool with a resume bundle
    take        claim a yielded task and return the resume bundle
    status      checkpoint age / yield count / next step per task

All writes are atomic/locked, every transition emits an event, and a task is
never yielded without a checkpoint: "throw it back" must not mean "lose it".
"""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys

try:
    import swarmlib as lib
except ImportError:  # pragma: no cover - direct execution fallback
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
    import swarmlib as lib


def _read_doc(path):
    if str(path) == "-":
        text = sys.stdin.read()
    else:
        target = pathlib.Path(path)
        if not target.is_file():
            raise lib.SwarmError("USAGE",
                                 "checkpoint file not found: %s" % target,
                                 lib.EXIT_USAGE)
        text = target.read_text(encoding="utf-8-sig")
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


def _lease_of(args, project, config, default=None):
    raw = getattr(args, "lease", None)
    if raw:
        return int(raw)
    policy = (project or {}).get("policy") or {}
    return int(default
               or policy.get("lease_seconds")
               or lib.config_get(config, "defaults.lease_seconds", 1800))


def cmd_checkpoint(args, ctx):
    agent = ctx.require_agent()
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    config = ctx.config
    task_id = args.task
    lib.ensure_project_writable(project, pdir, "checkpoint")
    doc = _read_doc(args.file)
    lease = 0
    if getattr(args, "renew", False) or getattr(args, "lease", None):
        lease = _lease_of(args, project, config)
    written = lib.write_checkpoint(
        pdir, project, agent, task_id, doc, config,
        client=ctx.client, session_id=ctx.session_id,
        renew_lease=lease, token=_fencing_token(args))
    checkpoint = written["checkpoint"]
    data = {"task_id": task_id,
            "checkpoint": checkpoint,
            "seq": checkpoint["seq"],
            "attempt": checkpoint.get("attempt"),
            "next_step": checkpoint.get("next_step"),
            "interval_seconds": written["interval_seconds"],
            "path": written["path"]}
    if written.get("claim"):
        data["claim"] = written["claim"]
    lines = ["checkpoint %s#%d saved (every %ds)"
             % (task_id, checkpoint["seq"], written["interval_seconds"])]
    return lib.Result("handover.checkpoint", project["project_id"], data, lines)


def cmd_yield(args, ctx):
    agent = ctx.require_agent()
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    config = ctx.config
    task_id = args.task
    lib.ensure_project_active(project, pdir)
    doc = _read_doc(args.file) if getattr(args, "file", None) else None
    result = lib.yield_task(
        pdir, project, agent, ctx.client, ctx.session_id, task_id,
        args.reason, config, token=_fencing_token(args),
        resume_after=getattr(args, "resume_after", None),
        by=getattr(args, "by", None), force=bool(getattr(args, "force", False)),
        checkpoint_doc=doc)
    lines = ["yielded %s (%s) -> ready; attempt %d"
             % (task_id, result["reason"], result["attempt"]),
             "resume brief: %s" % (result["resume_brief"] or "(empty)")]
    return lib.Result("handover.yield", project["project_id"], result, lines)


def _claim_or_takeover(ctx, project, task_id, lease, reason):
    """Reuse claim_task.py so append/fencing/concurrency semantics stay single-sourced.

    A yielded task is ``ready`` with no claim -> plain ``claim``. A task whose
    holder died is still claimed -> ``takeover``.
    """
    script = pathlib.Path(__file__).resolve().parent / "claim_task.py"
    pdir = lib.project_dir(ctx.home, project["project_id"])
    mode = "takeover" if lib.claim_path(pdir, task_id).is_file() else "claim"
    argv = [sys.executable, str(script), mode,
            "--task", task_id, "--lease", str(lease),
            "--home", str(ctx.home),
            "--project", project["project_id"],
            "--agent", ctx.require_agent(),
            "--client", ctx.client, "--json"]
    if mode == "takeover":
        argv.extend(["--reason", reason])
    proc = subprocess.run(argv, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True, encoding="utf-8")
    try:
        envelope = json.loads(proc.stdout or "{}")
    except ValueError:
        raise lib.SwarmError(
            "HANDOVER_TAKE_FAILED",
            "claim_task.py takeover returned non-JSON output: %s"
            % (proc.stderr or proc.stdout or "")[-400:],
            lib.EXIT_INTERNAL)
    if proc.returncode != 0 or not envelope.get("ok"):
        error = envelope.get("error") or {}
        raise lib.SwarmError(
            error.get("code") or "HANDOVER_TAKE_FAILED",
            error.get("message") or "claim_task.py takeover failed",
            int(proc.returncode or lib.EXIT_CONFLICT),
            dict(error.get("details") or {}))
    return envelope.get("data") or {}


def cmd_take(args, ctx):
    agent = ctx.require_agent()
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    config = ctx.config
    task_id = args.task
    lib.ensure_project_active(project, pdir)
    lease = _lease_of(args, project, config)
    claim_data = {}
    if not getattr(args, "no_claim", False):
        claim_data = _claim_or_takeover(
            ctx, project, task_id, lease,
            getattr(args, "reason", None) or "resume after handover")
    else:
        claim = lib.renew_live_claim(
            pdir, project["project_id"], agent, ctx.client, ctx.session_id,
            task_id, lease, config)
        claim_data = {"claim": claim}
    bundle = lib.resume_bundle(pdir, task_id)
    task = lib.read_task(pdir, task_id)
    attempt = (bundle or {}).get("attempt") or lib.handover_attempt(pdir, task_id)
    lib.emit_event(
        pdir, project["project_id"], agent, ctx.client, ctx.session_id,
        "task.resumed",
        "resumed %s (attempt %d)" % (task_id, attempt),
        task_id=task_id,
        details={"from_agent": (bundle or {}).get("from_agent"),
                 "reason": (bundle or {}).get("reason"),
                 "attempt": attempt,
                 "has_bundle": bundle is not None,
                 "next_step": (bundle or {}).get("next_step")},
        config=config)
    data = {"task_id": task_id,
            "claim": claim_data.get("claim"),
            "task_status": task.get("status"),
            "attempt": attempt,
            "resume": bundle,
            "next_step": (bundle or {}).get("next_step"),
            "workspace": (bundle or {}).get("workspace"),
            "do_not_redo": (bundle or {}).get("do_not_redo") or []}
    lines = ["resumed %s (attempt %d)" % (task_id, attempt)]
    if bundle:
        lines.append("next: %s" % (bundle.get("next_step") or "(no next_step)"))
    else:
        lines.append("no handover bundle: this task has no prior yield")
    return lib.Result("handover.take", project["project_id"], data, lines)


def cmd_status(args, ctx):
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    config = ctx.config
    task_ids = []
    if getattr(args, "task", None):
        task_ids = [args.task]
    else:
        for claim in lib.live_claims(pdir):
            if claim.get("task_id") and claim["task_id"] not in task_ids:
                task_ids.append(claim["task_id"])
        for task in lib.all_tasks(pdir):
            task_id = task.get("task_id")
            if (task_id and task_id not in task_ids
                    and lib.handover_bundles(pdir, task_id)):
                task_ids.append(task_id)
    rows = []
    for task_id in sorted(task_ids):
        row = lib.task_handover_state(pdir, task_id, config)
        try:
            task = lib.read_task(pdir, task_id)
            row["status"] = task.get("status")
            row["title"] = task.get("title")
            claim = task.get("claim") or {}
            row["holder"] = claim.get("agent_id")
        except lib.SwarmError:
            row["status"] = None
        rows.append(row)
    data = {"project_id": project["project_id"], "tasks": rows,
            "settings": lib.checkpoint_settings(project, config)}
    stale = [row["task_id"] for row in rows if row.get("checkpoint_stale")]
    lines = ["%d task(s) tracked, %d with a stale checkpoint"
             % (len(rows), len(stale))]
    for row in rows:
        lines.append("%s %s holder=%s ckpt_age=%ss yields=%s next=%s"
                     % (row["task_id"], row.get("status"),
                        row.get("holder") or "-",
                        row.get("checkpoint_age_seconds"),
                        row.get("yields"),
                        (row.get("next_step") or "-")[:60]))
    return lib.Result("handover.status", project["project_id"], data, lines)


def add_subcommands(subparsers, top):
    checkpoint = lib.add_subcommand(
        subparsers, "checkpoint",
        "record progress + context for a held task (optionally renew)")
    checkpoint.add_argument("--task", required=True)
    checkpoint.add_argument("--file", required=True,
                            help="checkpoint JSON file, or - for stdin")
    checkpoint.add_argument("--renew", action="store_true",
                            help="also renew the lease")
    checkpoint.add_argument("--lease", type=int)
    checkpoint.add_argument("--fencing-token", dest="fencing_token")
    checkpoint.set_defaults(handler=cmd_checkpoint)

    yielding = lib.add_subcommand(
        subparsers, "yield",
        "hand a held task back to the pool with a resume bundle")
    yielding.add_argument("--task", required=True)
    yielding.add_argument("--reason", required=True,
                          choices=list(lib.HANDOVER_REASONS))
    yielding.add_argument("--file",
                          help="final checkpoint JSON file, or - for stdin")
    yielding.add_argument("--resume-after", dest="resume_after", type=int,
                          help="seconds the original holder keeps a reclaim "
                               "preference (rate limits are usually brief)")
    yielding.add_argument("--force", action="store_true")
    yielding.add_argument("--by",
                          help="actor recorded in the event (defaults to --agent)")
    yielding.add_argument("--fencing-token", dest="fencing_token")
    yielding.set_defaults(handler=cmd_yield)

    take = lib.add_subcommand(
        subparsers, "take",
        "claim a yielded task and return the resume bundle")
    take.add_argument("--task", required=True)
    take.add_argument("--lease", type=int)
    take.add_argument("--reason", default="resume after handover")
    take.add_argument("--no-claim", dest="no_claim", action="store_true",
                      help="the caller already holds the claim")
    take.set_defaults(handler=cmd_take)

    status = lib.add_subcommand(
        subparsers, "status",
        "checkpoint age / yield count / next step per task")
    status.add_argument("--task")
    status.set_defaults(handler=cmd_status)


def _handler(args, ctx):
    handler = getattr(args, "handler", None)
    if handler is None:
        raise lib.SwarmError(
            "USAGE",
            "a subcommand is required: checkpoint|yield|take|status",
            lib.EXIT_USAGE)
    return handler(args, ctx)


def main(argv=None):
    return lib.run("handover", __doc__, add_subcommands, _handler, argv)


if __name__ == "__main__":
    sys.exit(main())
