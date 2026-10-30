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
import sys

import swarmlib as lib

TEST_REQUIRED_TYPES = ("implementation", "testing", "integration")
CHECK_KEYS = ("artifacts_exist", "hashes_match", "tests_passed",
              "acceptance_complete")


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
            resolved = lib.resolve_artifact_path(pdir, rel)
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
    if task_type in TEST_REQUIRED_TYPES:
        passed = any(int(entry.get("exit_code", 1)) == 0 for entry in tests)
        if not passed:
            checks["tests_passed"] = False
            problems.append("task type %r requires at least one test with "
                            "exit_code 0" % task_type)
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
    errors = list(lib.validate_doc("delivery", delivery))
    errors.extend(problems)
    data = {"checks": checks, "errors": errors, "valid": not errors,
            "delivery": delivery}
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
    lib.ensure_project_active(project, pdir)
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
    errors = lib.validate_doc("delivery", delivery)
    if errors:
        raise lib.SwarmError("SCHEMA_INVALID",
                             "delivery is invalid: %s" % "; ".join(errors[:5]),
                             lib.EXIT_USAGE, {"errors": errors})

    def build(delivery_id):
        generated = copy.deepcopy(delivery)
        generated["delivery_id"] = delivery_id
        return generated

    with lib.lock(pdir, "project", timeout=lib.lock_timeout_of(config),
                  stale_seconds=lib.stale_lock_of(config)):
        written = lib.allocate_numbered(pdir, "delivery", build)
    try:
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
            lib.write_json_versioned(lib.task_path(pdir, task_id), merged,
                                     current.get("version"))
    except Exception:
        try:
            lib.delivery_path(pdir, written["delivery_id"]).unlink()
        except OSError:
            pass
        raise
    lib.update_agent_tasks(pdir, agent)
    lib.emit_event(pdir, project["project_id"], agent, ctx.client, ctx.session_id,
                   "delivery.submitted",
                   "submitted %s for %s" % (written["delivery_id"], task_id),
                   task_id=task_id,
                   details={"delivery_id": written["delivery_id"],
                            "checks": checks},
                   config=config)
    data = {"delivery": written, "checks": checks,
            "problems": problems, "task_status": "review"}
    lines = ["submitted %s for %s (checks: %s)"
             % (written["delivery_id"], task_id,
                ", ".join("%s=%s" % (key, checks[key]) for key in CHECK_KEYS))]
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
    lib.ensure_project_active(project, pdir)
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
    policy = project.get("policy") or {}
    if (task.get("risk_level") == "high"
            and policy.get("require_independent_verification_for_high_risk",
                           True)
            and verifier == delivery.get("agent_id")
            and not allow_self_verify):
        return checks, errors, lib.SwarmError(
            "PERMISSION_DENIED",
            "risk_level high requires independent verification; --by %s is the "
            "submitter (pass --allow-self-verify only with explicit approval)"
            % verifier,
            lib.EXIT_POLICY,
            {"task_id": task.get("task_id"), "verifier": verifier,
             "submitter": delivery.get("agent_id")})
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
        # Fail path: delivery rejected, task back to in_progress.
        with lib.lock(pdir, "project", timeout=lib.lock_timeout_of(config),
                      stale_seconds=lib.stale_lock_of(config)):
            current_delivery = _find_delivery(pdir,
                                              delivery.get("delivery_id"))
            rejected = copy.deepcopy(current_delivery)
            rejected["status"] = "rejected"
            rejected["checks"] = checks
            rejected["verified_at"] = lib.ts_str()
            rejected["verified_by"] = verifier
            lib.write_json_versioned(
                lib.delivery_path(pdir, delivery.get("delivery_id")), rejected,
                current_delivery.get("version"))
        task_status = task.get("status")
        if task_status == "review":
            with lib.lock(pdir, "task-{}".format(task["task_id"]),
                          timeout=lib.lock_timeout_of(config),
                          stale_seconds=lib.stale_lock_of(config)):
                current = lib.read_task(pdir, task["task_id"])
                merged = copy.deepcopy(current)
                merged["status"] = "in_progress"
                lib.write_json_versioned(lib.task_path(pdir, task["task_id"]),
                                         merged, current.get("version"))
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
        current_delivery = _find_delivery(pdir, delivery.get("delivery_id"))
        verified = copy.deepcopy(current_delivery)
        verified["status"] = "verified"
        verified["checks"] = checks
        verified["verified_at"] = now
        verified["verified_by"] = verifier
        written_delivery = lib.write_json_versioned(
            lib.delivery_path(pdir, delivery.get("delivery_id")), verified,
            current_delivery.get("version"))
    try:
        with lib.lock(pdir, "task-{}".format(task["task_id"]),
                      timeout=lib.lock_timeout_of(config),
                      stale_seconds=lib.stale_lock_of(config)):
            current = lib.read_task(pdir, task["task_id"])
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
            live_claim = None
            claim_file = lib.claim_path(pdir, task["task_id"])
            if claim_file.is_file():
                live_claim = lib.read_json(claim_file)
                lib.archive_claim(pdir, live_claim, "completed")
                claim_file.unlink()
            merged["claim"] = None
            lib.write_json_versioned(lib.task_path(pdir, task["task_id"]),
                                     merged, current.get("version"))
    except Exception:
        # Roll the delivery back so a retry is possible.
        try:
            with lib.lock(pdir, "project",
                          timeout=lib.lock_timeout_of(config),
                          stale_seconds=lib.stale_lock_of(config)):
                rollback = lib.read_json(
                    lib.delivery_path(pdir, written_delivery["delivery_id"]))
                rollback["status"] = "submitted"
                rollback["verified_at"] = None
                rollback["verified_by"] = None
                lib.write_json_versioned(
                    lib.delivery_path(pdir, written_delivery["delivery_id"]),
                    rollback, rollback.get("version"))
        except Exception:
            pass
        raise
    if live_claim is not None:
        lib.update_agent_tasks(pdir, live_claim.get("agent_id"),
                               remove=task["task_id"])
    lib.emit_event(pdir, project["project_id"], actor, ctx.client, ctx.session_id,
                   "delivery.verified",
                   "verified %s for %s" % (written_delivery["delivery_id"],
                                           task["task_id"]),
                   task_id=task["task_id"],
                   details={"delivery_id": written_delivery["delivery_id"],
                            "verified_by": verifier, "checks": checks},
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
            "verifier": verifier}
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
    lib.ensure_project_active(project, pdir)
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
    with lib.lock(pdir, "project", timeout=lib.lock_timeout_of(config),
                  stale_seconds=lib.stale_lock_of(config)):
        current = _find_delivery(pdir, delivery["delivery_id"])
        rejected = copy.deepcopy(current)
        rejected["status"] = "rejected"
        rejected["verified_at"] = now
        rejected["verified_by"] = actor
        written = lib.write_json_versioned(
            lib.delivery_path(pdir, delivery["delivery_id"]), rejected,
            current.get("version"))
    if task.get("status") == "review":
        with lib.lock(pdir, "task-{}".format(task_id),
                      timeout=lib.lock_timeout_of(config),
                      stale_seconds=lib.stale_lock_of(config)):
            current_task = lib.read_task(pdir, task_id)
            merged = copy.deepcopy(current_task)
            merged["status"] = "in_progress"
            lib.write_json_versioned(lib.task_path(pdir, task_id), merged,
                                     current_task.get("version"))
    lib.emit_event(pdir, project["project_id"], actor, ctx.client, ctx.session_id,
                   "delivery.rejected",
                   "rejected %s for %s: %s"
                   % (delivery["delivery_id"], task_id, reason),
                   task_id=task_id,
                   details={"delivery_id": delivery["delivery_id"],
                            "reason": reason},
                   config=config)
    data = {"delivery": written, "task_id": task_id, "task_status": "in_progress",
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
