#!/usr/bin/env python3
"""Deterministic end-to-end smoke test for the input automation layer.

The runner drives the same CLI contract a real swarm uses:

    init -> input setup -> input validate -> launch --dry-run
         -> simulated goal-forwarding enter -> dispatch --no-verify

It never starts a real client.  The target client is simulated by running the
normal goal-forwarding ``discover_project.py enter`` command, which writes the
``agent.joined`` event the broker treats as non-forgeable JOINED evidence.  As
a second safety net, the target client's launch command is replaced with a
nonexistent binary: if join detection ever regresses, the dispatch stage fails
with COMMAND_NOT_FOUND instead of spawning a real client.

Two guard stages prove that the documented rejections still fire:

* ``INPUT_CONFIG_INVALID`` when a client uses an unknown adapter;
* ``INPUT_WORKDIR_MISMATCH`` when a join comes from the wrong directory.

The throwaway config pins ``input.auto_dispatch`` to false before the simulated
enter. A freshly generated config omits that key and the enter path treats a
missing value as ON, so without the pin the ``action=created`` entry would
forward the goal to the other enabled client (``dsh``) through its real desktop
adapter. The ``simulated_enter`` stage additionally asserts that no
auto-dispatch result came back.

Everything runs inside a throwaway ``tempfile.mkdtemp()`` swarm home.  The
module imports only the Python standard library, so it can run on a bare
Python 3.9+ install with no optional desktop automation packages.

Usage::

    python scripts/input/smoke.py --json
    python scripts/input/smoke.py --keep-home --json   # inspect the temp home

Exit code 0 means every stage passed; 1 means at least one stage failed.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time

SCRIPTS_DIR = pathlib.Path(__file__).resolve().parent.parent

DEFAULT_GOAL = "agent-swarm input automation smoke"
INITIATOR_CLIENT = "dsh"
TARGET_CLIENT = "claude_code"
SANDBOX_COMMAND = "__input_smoke_no_such_client__"
UNKNOWN_ADAPTER = "not_a_client"
INITIATOR_AGENT = "A-smoke-initiator"
TARGET_AGENT = "A-smoke-claude"
WRONG_DIR_AGENT = "A-smoke-wrong"

# Environment variables the child CLIs would otherwise inherit from the
# developer's shell.  Scrubbing them guarantees the smoke can never touch a
# real swarm home even if a --home flag were forgotten.
_SCRUBBED_ENV = (
    "AGENT_SWARM_HOME", "AGENT_SWARM_AGENT", "AGENT_SWARM_CLIENT",
    "AGENT_SWARM_SESSION", "AGENT_SWARM_PROJECT", "AGENT_SWARM_ELECTION",
    "AGENT_SWARM_TRACE_ID", "AGENT_SWARM_NO_INPUT_SETUP",
    "AGENT_SWARM_NO_AUTO_DISPATCH",
)


class _Abort(Exception):
    """Stop the happy path after the first failed stage."""


def _decode(raw):
    if raw is None:
        return ""
    if isinstance(raw, bytes):
        return raw.decode("utf-8", "replace")
    return str(raw)


def _child_env():
    """Environment for child CLIs: isolated home, no election, no wizard."""
    env = {key: value for key, value in os.environ.items()
           if key not in _SCRUBBED_ENV}
    env.update({
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
        "AGENT_SWARM_ELECTION": "off",
        "AGENT_SWARM_NO_INPUT_SETUP": "1",
    })
    return env


def _invoke(script, args, cwd, timeout):
    """Run one CLI command and return its exit code plus JSON envelope."""
    argv = ([sys.executable, str(SCRIPTS_DIR / script)]
            + [str(item) for item in args])
    try:
        proc = subprocess.run(
            argv, cwd=str(cwd), env=_child_env(),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=max(1.0, float(timeout)))
    except subprocess.TimeoutExpired as exc:
        return {"argv": argv, "exit_code": None, "payload": None,
                "stdout": _decode(exc.stdout),
                "stderr": "timed out after %ss" % timeout}
    except OSError as exc:
        return {"argv": argv, "exit_code": None, "payload": None,
                "stdout": "", "stderr": "%s: %s" % (type(exc).__name__, exc)}
    stdout = _decode(proc.stdout)
    payload = None
    if stdout.strip():
        try:
            payload = json.loads(stdout)
        except ValueError:
            payload = None
    return {"argv": argv, "exit_code": proc.returncode, "payload": payload,
            "stdout": stdout, "stderr": _decode(proc.stderr)}


def _error_code(payload):
    if not isinstance(payload, dict):
        return ""
    error = payload.get("error")
    return str((error or {}).get("code") or "") if isinstance(error, dict) else ""


def _record(stages, name, ok, started=None, **fields):
    row = {"name": name, "ok": bool(ok)}
    if started is not None:
        row["duration_seconds"] = round(time.monotonic() - started, 3)
    row.update(fields)
    stages.append(row)
    return row


def _diagnostics(run):
    return {"stdout_tail": run["stdout"][-1200:],
            "stderr_tail": run["stderr"][-1200:]}


def _exec_ok(stages, name, script, args, cwd, timeout,
             check=None, fields=None):
    """Run a stage that must exit 0 with ``ok: true``; abort on failure."""
    started = time.monotonic()
    run = _invoke(script, args, cwd, timeout)
    payload = run["payload"]
    data = payload.get("data") if isinstance(payload, dict) else None
    data = data if isinstance(data, dict) else {}
    ok = (run["exit_code"] == 0 and isinstance(payload, dict)
          and payload.get("ok") is True)
    problem = ""
    if ok and check is not None:
        problem = check(data) or ""
        ok = not problem
    extra = dict(fields(data) if fields else {})
    row = _record(stages, name, ok, started=started,
                  exit_code=run["exit_code"], error_code=_error_code(payload),
                  **extra)
    if not ok:
        row["error"] = problem or "stage failed"
        row.update(_diagnostics(run))
        raise _Abort(name)
    return data


def _exec_error(stages, name, script, args, cwd, timeout,
                expected_code, expected_exit):
    """Run a stage that must fail with one documented error code."""
    started = time.monotonic()
    run = _invoke(script, args, cwd, timeout)
    payload = run["payload"]
    actual = _error_code(payload)
    ok = (run["exit_code"] == expected_exit
          and isinstance(payload, dict) and payload.get("ok") is False
          and actual == expected_code)
    row = _record(stages, name, ok, started=started,
                  exit_code=run["exit_code"],
                  expected_exit_code=expected_exit,
                  error_code=actual, expected_error_code=expected_code)
    if not ok:
        row["error"] = "expected %s (exit %s)" % (expected_code, expected_exit)
        row.update(_diagnostics(run))
        raise _Abort(name)
    return payload


def _patch_client(home, client_id, mutate):
    """Apply one mutation to ``clients.<id>`` in the throwaway config."""
    path = pathlib.Path(home) / "input" / "clients.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    value = (document.get("clients") or {}).get(client_id)
    if not isinstance(value, dict):
        raise _Abort("input_config")
    mutate(value)
    path.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")


def _disable_auto_dispatch(home):
    """Pin auto-dispatch off in the throwaway config and return the value.

    A fresh config omits ``input.auto_dispatch``; the enter path treats a
    missing key as ON. Writing ``false`` keeps the simulated enter from
    forwarding the goal to the other enabled client through its real adapter.
    """
    path = pathlib.Path(home) / "input" / "clients.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    input_cfg = document.get("input")
    if not isinstance(input_cfg, dict):
        input_cfg = {}
        document["input"] = input_cfg
    input_cfg["auto_dispatch"] = False
    path.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    written = json.loads(path.read_text(encoding="utf-8"))
    return (written.get("input") or {}).get("auto_dispatch")


def _sandbox_target(home):
    def mutate(value):
        launch = value.setdefault("launch", {})
        launch["command"] = SANDBOX_COMMAND
    _patch_client(home, TARGET_CLIENT, mutate)


def _break_adapter(home):
    def mutate(value):
        value["adapter"] = UNKNOWN_ADAPTER
    _patch_client(home, INITIATOR_CLIENT, mutate)


def _auto_dispatch_status(data):
    """Normalize the optional enter auto-dispatch result to one status word."""
    value = data.get("auto_dispatch") if isinstance(data, dict) else None
    if isinstance(value, dict):
        return str(value.get("status") or "UNKNOWN").upper()
    if value is None or value == "":
        return "NONE"
    return str(value).upper()


def _check_enter(data):
    status = _auto_dispatch_status(data)
    if status in ("NONE", "SKIPPED"):
        return ""
    return "auto_dispatch unexpectedly ran: %s" % status



def _check_dry_run(data):
    states = data.get("states") or {}
    if INITIATOR_CLIENT in states:
        return "initiator %s must be excluded from dispatch targets" % INITIATOR_CLIENT
    if states.get(TARGET_CLIENT) != "DRY_RUN":
        return "expected %s DRY_RUN, got %r" % (TARGET_CLIENT,
                                                states.get(TARGET_CLIENT))
    return ""


def _check_dispatch(data):
    states = data.get("states") or {}
    joined = data.get("joined") or []
    if states.get(TARGET_CLIENT) != "JOINED":
        return "expected %s JOINED, got %r" % (TARGET_CLIENT,
                                               states.get(TARGET_CLIENT))
    if TARGET_CLIENT not in joined:
        return "JOINED client missing from joined list"
    if data.get("failed"):
        return "unexpected failed clients: %r" % (data.get("failed"),)
    if data.get("status") != "COMPLETED":
        return "expected COMPLETED, got %r" % (data.get("status"),)
    return ""


def _fields_init(data):
    return {"home": data.get("home"), "home_created": data.get("created"),
            "config_created": data.get("config_created")}


def _fields_setup(data):
    return {"enabled": list(data.get("enabled") or [])}


def _fields_validate(data):
    return {"clients": data.get("clients")}


def _fields_launch(data):
    states = data.get("states") or {}
    return {"launch_id": data.get("launch_id"), "states": states,
            "initiator_excluded": INITIATOR_CLIENT not in states,
            "target_state": states.get(TARGET_CLIENT)}


def _env_no_auto_dispatch():
    value = str(os.environ.get("AGENT_SWARM_NO_AUTO_DISPATCH") or "")
    return value.strip().lower() in ("1", "true", "yes", "on")


def _fields_enter(data):
    status = _auto_dispatch_status(data)
    effective = "SKIPPED" if status == "NONE" and _env_no_auto_dispatch() else status
    return dict([("project_id", data.get("project_id")),
                 ("action", data.get("action")),
                 ("needs_plan", data.get("needs_plan")),
                 ("auto_dispatch", effective),
                 ("enter_auto_dispatch", status),
                 ("auto_dispatch_not_run", status in ("NONE", "SKIPPED"))])


def _fields_dispatch(data):
    states = data.get("states") or {}
    return {"launch_id": data.get("launch_id"),
            "status": data.get("status"), "states": states,
            "joined": list(data.get("joined") or []),
            "client": TARGET_CLIENT, "state": states.get(TARGET_CLIENT)}


def _run_happy_path(stages, home, workdir, goal_file, timeout):
    """Run the ordered happy-path stages; returns launch/project/result."""
    _exec_ok(stages, "init", "init_swarm.py",
             ["init", "--no-input-setup", "--home", home, "--json"],
             workdir, timeout, fields=_fields_init)
    _exec_ok(stages, "input_setup", "swarm.py",
             ["input", "setup", "--home", home, "--non-interactive",
              "--enable", "%s,%s" % (INITIATOR_CLIENT, TARGET_CLIENT),
              "--json"],
             workdir, timeout, fields=_fields_setup)
    auto_dispatch = _disable_auto_dispatch(home)
    _record(stages, "input_auto_dispatch_off", auto_dispatch is False,
            auto_dispatch=auto_dispatch)
    _sandbox_target(home)
    _record(stages, "input_sandbox", True,
            client=TARGET_CLIENT, command=SANDBOX_COMMAND)
    _exec_ok(stages, "input_validate", "swarm.py",
             ["input", "validate", "--home", home, "--json"],
             workdir, timeout, fields=_fields_validate)
    launch = _exec_ok(
        stages, "launch_dry_run", "swarm.py",
        ["launch", "--home", home, "--client", INITIATOR_CLIENT,
         "--agent", INITIATOR_AGENT, "--goal-file", goal_file,
         "--working-directory", workdir, "--targets",
         "%s,%s" % (INITIATOR_CLIENT, TARGET_CLIENT),
         "--dry-run", "--json"],
        workdir, timeout, check=_check_dry_run, fields=_fields_launch)
    project = _exec_ok(
        stages, "simulated_enter", "discover_project.py",
        ["enter", "--home", home, "--goal-file", goal_file,
         "--agent", TARGET_AGENT, "--client", TARGET_CLIENT, "--json"],
        workdir, timeout, check=_check_enter, fields=_fields_enter)
    dispatch = _exec_ok(
        stages, "dispatch_no_verify", "swarm.py",
        ["input", "dispatch", "--home", home,
         "--launch", launch.get("launch_id"), "--no-verify", "--json"],
        workdir, timeout, check=_check_dispatch, fields=_fields_dispatch)
    return launch, project, dispatch


def _run_guards(stages, home, workdir, launch_id, timeout):
    """Run the documented rejection guards; each failure fails the smoke."""
    try:
        _exec_error(
            stages, "guard_workdir_mismatch", "swarm.py",
            ["input", "join", "--home", home, "--launch", launch_id,
             "--agent", WRONG_DIR_AGENT, "--client", TARGET_CLIENT,
             "--working-directory", home, "--json"],
            workdir, timeout,
            expected_code="INPUT_WORKDIR_MISMATCH", expected_exit=3)
    except _Abort:
        pass
    try:
        _break_adapter(home)
        _exec_error(
            stages, "guard_unknown_adapter", "swarm.py",
            ["input", "validate", "--home", home, "--json"],
            workdir, timeout,
            expected_code="INPUT_CONFIG_INVALID", expected_exit=2)
    except _Abort:
        pass


def run(keep_home=False, timeout=60.0, goal_text=DEFAULT_GOAL):
    """Run the smoke and return a structured pass/fail report.

    ``keep_home=True`` preserves the throwaway swarm home so a human can
    inspect it; the report always carries the home path.  On success with
    ``keep_home=False`` the temp home is deleted.  On failure it is preserved
    for debugging.
    """
    started = time.monotonic()
    stages = []
    home = pathlib.Path(tempfile.mkdtemp(prefix="agent-swarm-input-smoke-"))
    workdir = home / "work"
    workdir.mkdir(parents=True, exist_ok=True)
    goal_file = home / "goal.txt"
    goal_file.write_text(str(goal_text).strip() + "\n", encoding="utf-8")
    launch = {}
    project = {}
    dispatch = {}
    try:
        launch, project, dispatch = _run_happy_path(
            stages, home, workdir, goal_file, timeout)
        _run_guards(stages, home, workdir, launch.get("launch_id"), timeout)
    except _Abort:
        pass
    except Exception as exc:  # a smoke must report, never traceback
        _record(stages, "internal_error", False,
                error="%s: %s" % (type(exc).__name__, exc))

    joined = list(dispatch.get("joined") or [])
    ok = (bool(joined) and TARGET_CLIENT in joined
          and all(stage.get("ok") for stage in stages))
    if ok and not keep_home:
        shutil.rmtree(home, ignore_errors=True)
        cleanup = "deleted" if not home.exists() else "delete_failed"
    elif ok:
        cleanup = "kept"
    else:
        cleanup = "preserved_after_failure"

    report = {
        "ok": bool(ok),
        "home": str(home),
        "home_preserved": home.exists(),
        "home_deleted": cleanup == "deleted",
        "cleanup": cleanup,
        "keep_home": bool(keep_home),
        "goal": str(goal_text).strip(),
        "project_id": project.get("project_id"),
        "launch_id": launch.get("launch_id"),
        "joined": joined,
        "states": dict(dispatch.get("states") or {}),
        "duration_seconds": round(time.monotonic() - started, 3),
        "stages": stages,
    }
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Run the deterministic input automation smoke test.")
    parser.add_argument("--keep-home", action="store_true",
                        help="keep the throwaway swarm home for inspection")
    parser.add_argument("--json", action="store_true",
                        help="print the report as one JSON object")
    parser.add_argument("--timeout", type=float, default=60.0,
                        help="per-command timeout in seconds (default 60)")
    args = parser.parse_args(argv)
    report = run(keep_home=args.keep_home, timeout=args.timeout)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    else:
        for stage in report["stages"]:
            mark = "PASS" if stage.get("ok") else "FAIL"
            detail = stage.get("state") or stage.get("error_code") or ""
            print("%s %-24s %s" % (mark, stage.get("name"), detail))
        print("input smoke: %s (%.2fs, home %s, %s)"
              % ("ok" if report["ok"] else "FAILED",
                 report["duration_seconds"], report["home"],
                 report["cleanup"]))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
