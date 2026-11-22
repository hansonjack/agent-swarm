"""Broker: dispatch a launch to enabled clients and verify shared join acks."""

from __future__ import annotations

import json
import pathlib
import re
import subprocess
import sys
import time

import swarmlib as lib
from . import adapters, launch_store, registry
from .contract import DispatchResult, DispatchState


def _adapter_for(spec, config=None):
    cls = adapters.adapter_class(spec.adapter)
    if cls is None:
        return None
    return cls(spec, config or {})


def targets_for(cfg, launch):
    """Resolve targets, excluding the initiator and disabled clients."""
    initiator = launch.get("initiator") or {}
    initiator_client = str(initiator.get("client") or "")
    explicit = [str(item) for item in (launch.get("targets") or []) if item]
    rows = []
    for spec in registry.enabled_specs(cfg):
        if spec.client_id == initiator_client:
            continue
        if explicit and spec.client_id not in explicit:
            continue
        rows.append(spec)
    return rows


def _record(home, launch_id, client_id, state, message="", error="",
            details=None):
    row = {
        "client_id": client_id,
        "state": state,
        "message": message,
        "error": error,
        "details": dict(details or {}),
        "launch_id": launch_id,
    }
    launch_store.append_dispatch(home, launch_id, row)
    return row


def _record_result(home, launch_id, result: DispatchResult):
    return _record(home, launch_id, result.client_id, result.state,
                   result.message, result.error, result.details)


def _project_join_seen(home, launch, client_id):
    """True when the client entered the launch's project after it was created.

    With the goal-forwarding entry prompt the client runs the normal
    ``/agent-swarm <goal>`` flow instead of an explicit ``input join``; the
    project's ``agent.joined`` event is the equivalent, non-forgeable evidence.
    """
    project_id = launch.get("project_id")
    if not project_id:
        try:
            text = pathlib.Path(str(launch.get("goal_file") or "")).read_text(
                encoding="utf-8")
        except OSError:
            return False
        project_id = lib.deterministic_project_id(text)
    pdir = lib.project_dir(pathlib.Path(home), project_id)
    events_dir = pdir / "board" / "events"
    if not events_dir.is_dir():
        return False
    created = str(launch.get("created_at") or "")
    for path in sorted(events_dir.glob("*.jsonl")):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("type") != "agent.joined":
                continue
            if not lib.same_client(event.get("client"), client_id):
                continue
            if created and str(event.get("ts") or "") < created:
                continue
            return True
    return False


def _wait_acks(home, launch_id, pending, timeout):
    launch = launch_store.load_launch(home, launch_id)
    expected = launch.get("working_directory")
    deadline = time.monotonic() + max(0.0, float(timeout or 0))
    remaining = set(pending)
    while remaining and time.monotonic() < deadline:
        for client_id in list(remaining):
            acks = launch_store.find_acks(home, launch_id, client_id)
            if not acks:
                if _project_join_seen(home, launch, client_id):
                    _record(home, launch_id, client_id, DispatchState.JOINED,
                            "project join event observed (goal forwarded)")
                    remaining.discard(client_id)
                continue
            ack = acks[-1]
            actual = ack.get("working_directory")
            if expected and actual:
                try:
                    same = pathlib.Path(actual).resolve() == pathlib.Path(expected).resolve()
                except OSError:
                    same = False
                if not same:
                    _record(home, launch_id, client_id,
                            DispatchState.FAILED,
                            "joined from a different working directory",
                            "INPUT_WORKDIR_MISMATCH",
                            {"expected": expected, "actual": actual})
                    remaining.discard(client_id)
                    continue
            _record(home, launch_id, client_id, DispatchState.JOINED,
                    "shared join ack observed")
            remaining.discard(client_id)
        if remaining:
            time.sleep(0.25)
    return remaining


def dispatch_launch(home, launch_id: str, cfg: dict | None = None,
                    dry_run: bool = False, verify: bool = True,
                    verify_timeout: float | None = None,
                    adapter_classes=None) -> dict:
    """Dispatch one launch.  Returns a structured summary.

    ``adapter_classes`` is a test seam (a dict of adapter id -> class).
    """
    home = pathlib.Path(home)
    launch = launch_store.load_launch(home, launch_id)
    cfg = cfg or registry.load_config(home)
    specs = targets_for(cfg, launch)
    target_ids = [spec.client_id for spec in specs]
    if not launch.get("targets"):
        launch_store.set_targets(home, launch_id, target_ids)
    launch_store.update_status(home, launch_id, "DISPATCHING")
    pending = []
    for spec in specs:
        cls = (adapter_classes or {}).get(spec.adapter) if adapter_classes else None
        adapter = cls(spec, cfg) if cls else _adapter_for(spec, cfg)
        if adapter is None:
            _record(home, launch_id, spec.client_id,
                    DispatchState.SKIP_UNSUPPORTED, "no adapter registered",
                    "ADAPTER_NOT_FOUND")
            continue
        if (launch_store.find_acks(home, launch_id, spec.client_id)
                or _project_join_seen(home, launch, spec.client_id)):
            _record(home, launch_id, spec.client_id, DispatchState.JOINED,
                    "already joined")
            continue
        try:
            result = adapter.dispatch(launch_store.context(home, launch,
                                                           dry_run=dry_run))
        except lib.SwarmError as exc:
            result = DispatchResult(spec.client_id, DispatchState.FAILED,
                                    exc.message, exc.code, exc.details)
        except Exception as exc:  # one client must never crash the broker
            result = DispatchResult(spec.client_id, DispatchState.FAILED,
                                    "%s: %s" % (type(exc).__name__, exc),
                                    "INPUT_INTERNAL")
        row = _record_result(home, launch_id, result)
        if row.get("state") == DispatchState.SENT:
            pending.append(spec.client_id)
    if pending and verify and not dry_run:
        timeout = (verify_timeout if verify_timeout is not None
                   else float((cfg.get("input") or {}).get("verify_timeout_seconds") or 30))
        remaining = _wait_acks(home, launch_id, pending, timeout)
        for client_id in list(remaining):
            _record(home, launch_id, client_id, DispatchState.INPUT_UNCERTAIN,
                    "prompt sent but no shared join ack before timeout",
                    "JOIN_TIMEOUT")
    final_rows = launch_store.read_dispatch(home, launch_id)
    states = {}
    for row in final_rows:
        states[row.get("client_id")] = row.get("state")
    joined = sorted(cid for cid, state in states.items()
                    if state == DispatchState.JOINED)
    failed = sorted(cid for cid, state in states.items()
                    if state in (DispatchState.FAILED, DispatchState.INPUT_UNCERTAIN,
                                 DispatchState.SKIP_UNSUPPORTED))
    status = "COMPLETED" if not failed else ("PARTIAL" if joined else "FAILED")
    launch_store.update_status(home, launch_id, status,
                               joined=joined, failed=failed)
    return {"launch_id": launch_id, "status": status, "states": states,
            "joined": joined, "failed": failed, "dispatch": final_rows}


def probe(home, cfg, client_id: str):
    spec = registry.client_spec(cfg, client_id)
    if spec is None:
        raise lib.SwarmError("INPUT_CLIENT_NOT_FOUND",
                             "client %r is not in input config" % client_id,
                             lib.EXIT_NOT_FOUND)
    adapter = _adapter_for(spec, cfg)
    if adapter is None:
        raise lib.SwarmError("ADAPTER_NOT_FOUND",
                             "no adapter for %r" % spec.adapter,
                             lib.EXIT_USAGE)
    return adapter.probe()


def join_launch(home, launch_id: str, agent_id: str, client: str,
                session_id: str = "", extra_args=None,
                working_directory: str | None = None) -> dict:
    """Resolve a launch and enter the shared project, then write a join ack."""
    home = pathlib.Path(home)
    # AGENT_ID_RE only allows letters/digits/hyphens. Clients derive ids from
    # their client_id (e.g. "zhipu_autoclaw" -> "A-zhipu_autoclaw-jack") and the
    # underscore made join fail with exit 2 in the AutoClaw E2E. Normalize here
    # instead of making every adapter remember the rule.
    agent_id = re.sub(r"[^A-Za-z0-9-]+", "-", str(agent_id or "")).strip("-")
    if not agent_id:
        raise lib.SwarmError("USAGE", "agent id is empty after normalization",
                             lib.EXIT_USAGE)
    launch = launch_store.load_launch(home, launch_id)
    goal_file = pathlib.Path(launch.get("goal_file") or "")
    if not goal_file.is_file():
        raise lib.SwarmError("INPUT_LAUNCH_INVALID",
                             "launch goal file is missing",
                             lib.EXIT_NOT_FOUND)
    expected = pathlib.Path(launch.get("working_directory") or "").resolve() \
        if launch.get("working_directory") else None
    requested = pathlib.Path(working_directory).expanduser().resolve() \
        if working_directory else expected
    if expected is not None and requested is not None and requested != expected:
        raise lib.SwarmError(
            "INPUT_WORKDIR_MISMATCH",
            "join working directory %s does not match launch directory %s"
            % (requested, expected),
            lib.EXIT_CONFLICT,
            {"working_directory": str(requested), "expected": str(expected)})
    workdir = requested or pathlib.Path.cwd()
    if not workdir.is_dir():
        raise lib.SwarmError("INPUT_WORKDIR_INVALID",
                             "working directory does not exist: %s" % workdir,
                             lib.EXIT_USAGE,
                             {"working_directory": str(workdir)})
    script = pathlib.Path(__file__).resolve().parent.parent / "discover_project.py"
    argv = [sys.executable, str(script), "enter", "--goal-file", str(goal_file),
            "--agent", agent_id, "--client", client,
            "--home", str(home), "--json"]
    if session_id:
        argv.extend(["--session", session_id])
    argv.extend([str(item) for item in (extra_args or [])])
    proc = subprocess.run(
        argv,
        cwd=str(workdir),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8")
    if proc.returncode != 0:
        raise lib.SwarmError(
            "INPUT_JOIN_FAILED",
            "join command failed (%s): %s" % (proc.returncode,
                                              proc.stderr.strip()[:500]),
            lib.EXIT_CONFLICT, {"launch_id": launch_id, "argv": argv})
    try:
        envelope = json.loads(proc.stdout)
    except ValueError as exc:
        raise lib.SwarmError("INPUT_JOIN_FAILED",
                             "join command returned non-JSON output",
                             lib.EXIT_INTERNAL) from exc
    data = envelope.get("data") or {}
    project_id = data.get("project_id") or launch.get("project_id")
    ack = launch_store.write_ack(home, launch_id, client, agent_id,
                                 project_id=project_id,
                                 extra={"enter": data,
                                        "working_directory": str(workdir)})
    return {"launch_id": launch_id, "project_id": project_id,
            "working_directory": str(workdir), "ack": ack, "enter": data}
