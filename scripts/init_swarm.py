#!/usr/bin/env python3
"""Initialize and health-check the shared agent-swarm home.

Commands
--------
init   [--home PATH]
    Create the home, ``.lock/`` and ``projects/`` and write
    ``swarm.config.json`` when absent. Idempotent; prints the resolved home.
check  [--home PATH]
    Verify the home layout, writability and that every schema loads. Exits 4
    when the home is unhealthy.
"""

from __future__ import annotations

import os
import pathlib
import secrets
import sys
import time

import swarmlib as lib

SCHEMA_NAMES = [
    "project", "task", "event", "claim", "delivery",
    "agent", "handoff", "decision", "pheromone", "config",
    "approval", "note", "platform", "checkpoint", "handover",
]


def _home_state(home, created, config_created):
    return {
        "home": str(home),
        "created": bool(created),
        "config": str(home / "swarm.config.json"),
        "config_created": bool(config_created),
        "layout": {
            "lock_dir": str(home / ".lock"),
            "projects_dir": str(home / "projects"),
        },
    }


def cmd_init(args, ctx):
    home = pathlib.Path(ctx.home)
    existed = home.is_dir()
    lib.ensure_home(home)
    config_path = home / "swarm.config.json"
    config_created = False
    if not config_path.is_file():
        lib.write_json(config_path, lib.DEFAULT_CONFIG)
        config_created = True
    # Validate what we just wrote; a broken home must not be reported healthy.
    lib.load_config(home)
    data = _home_state(home, not existed, config_created)
    lines = ["swarm home: %s%s" % (home, "" if existed else " (created)")]
    if config_created:
        lines.append("wrote %s" % config_path)
    # v1.13 install-time input setup.  Only prompt on a real terminal and only
    # when no input config exists; non-interactive/CI installs stay silent.
    try:
        from input import registry as input_registry, setup as input_setup
        should_prompt = (not getattr(args, "no_input_setup", False)
                         and sys.stdin.isatty()
                         and not os.environ.get("AGENT_SWARM_NO_INPUT_SETUP")
                         and not input_registry.config_exists(home))
        if should_prompt:
            try:
                input_setup.configure(home)
                lines.append("input clients configured (see %s)"
                             % input_registry.config_path(home))
            except Exception as exc:  # never fail init because a wizard failed
                lines.append("input setup skipped: %s" % exc)
    except Exception:
        pass
    try:
        from input import registry as input_registry
        if not input_registry.config_exists(home):
            lines.append("input automation not configured; run "
                         "`python scripts/swarm.py input setup` to choose clients")
    except Exception:
        pass
    return lib.Result("init_swarm.init", None, data, lines)


def _check_home(home):
    checks = {}
    warnings = []

    def record(name, ok, detail=""):
        checks[name] = {"ok": bool(ok), "detail": detail}
        return ok

    record("home_exists", home.is_dir(), str(home))
    record("lock_dir", (home / ".lock").is_dir(), str(home / ".lock"))
    record("projects_dir", (home / "projects").is_dir(), str(home / "projects"))

    writable = True
    detail = ""
    if home.is_dir():
        probe = home / (".write-probe.%s.tmp" % secrets.token_hex(4))
        try:
            probe.write_text("probe", encoding="utf-8")
            probe.unlink()
        except OSError as exc:
            writable = False
            detail = str(exc)
    else:
        writable = False
        detail = "home missing"
    record("writable", writable, detail)

    # A16.1 fast single-process share subset (no subprocesses).
    share_capable = home.is_dir() and writable
    timings = []
    if share_capable:
        probe = home / (".excl-probe.%s.tmp" % secrets.token_hex(4))
        started = time.perf_counter()
        ok_excl = False
        excl_detail = ""
        try:
            fd = os.open(str(probe), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            try:
                os.write(fd, b"share-probe")
                os.fsync(fd)
            finally:
                os.close(fd)
            ok_excl = probe.read_bytes() == b"share-probe"
            probe.unlink()
            excl_detail = "O_EXCL create+fsync+delete"
        except OSError as exc:
            excl_detail = str(exc)
        elapsed = (time.perf_counter() - started) * 1000.0
        timings.append(elapsed)
        record("share_o_excl", ok_excl, "%s in %.2fms" % (excl_detail, elapsed))

        first = home / (".replace-a.%s.tmp" % secrets.token_hex(4))
        second = home / (".replace-b.%s.tmp" % secrets.token_hex(4))
        target = home / (".replace-target.%s.tmp" % secrets.token_hex(4))
        started = time.perf_counter()
        ok_replace = False
        replace_detail = ""
        try:
            first.write_text("A", encoding="utf-8")
            os.replace(str(first), str(target))
            value_a = target.read_text(encoding="utf-8")
            second.write_text("B", encoding="utf-8")
            os.replace(str(second), str(target))
            value_b = target.read_text(encoding="utf-8")
            ok_replace = value_a == "A" and value_b == "B"
            replace_detail = "read-back=%r/%r" % (value_a, value_b)
        except OSError as exc:
            replace_detail = str(exc)
        finally:
            for leftover in (first, second, target):
                try:
                    leftover.unlink()
                except OSError:
                    pass
        elapsed = (time.perf_counter() - started) * 1000.0
        timings.append(elapsed)
        record("share_replace", ok_replace,
               "%s in %.2fms" % (replace_detail, elapsed))

        append_path = home / (".append-probe.%s.tmp" % secrets.token_hex(4))
        started = time.perf_counter()
        ok_append = False
        append_detail = ""
        try:
            with open(append_path, "a", encoding="utf-8") as fh:
                fh.write("line1\n")
                fh.flush()
                os.fsync(fh.fileno())
            with open(append_path, "a", encoding="utf-8") as fh:
                fh.write("line2\n")
                fh.flush()
                os.fsync(fh.fileno())
            lines = append_path.read_text(encoding="utf-8").splitlines()
            ok_append = lines == ["line1", "line2"]
            append_detail = "lines=%r" % (lines,)
        except OSError as exc:
            append_detail = str(exc)
        finally:
            try:
                append_path.unlink()
            except OSError:
                pass
        elapsed = (time.perf_counter() - started) * 1000.0
        timings.append(elapsed)
        record("share_append", ok_append,
               "%s in %.2fms" % (append_detail, elapsed))

        worst = max(timings) if timings else 0.0
        if worst > 200:
            message = ("share latency %.1fms/op > 200ms/op on %s; run "
                       "`swarm.py verify-share --home %s` and raise "
                       "stale_lock_seconds/lease_seconds" % (worst, home, home))
            warnings.append(message)
            record("share_latency", True, "warning: " + message)
        else:
            record("share_latency", True,
                   "worst %.2fms/op (<= 200ms/op)" % worst)
    else:
        for name in ("share_o_excl", "share_replace", "share_append",
                     "share_latency"):
            record(name, False, "home is not writable")

    config_path = home / "swarm.config.json"
    if config_path.is_file():
        try:
            lib.load_config(home)
            record("config_valid", True, str(config_path))
        except lib.SwarmError as exc:
            record("config_valid", False, exc.message)
    else:
        record("config_valid", True, "absent (defaults apply)")

    schemas_ok = True
    failed = []
    for name in SCHEMA_NAMES:
        try:
            schema = lib.load_schema(name)
            lib.validate_instance(schema, {})
        except lib.SwarmError as exc:
            schemas_ok = False
            failed.append("%s: %s" % (name, exc.message))
    record("schemas", schemas_ok, "; ".join(failed))
    return checks, warnings


def cmd_check(args, ctx):
    checks, warnings = _check_home(pathlib.Path(ctx.home))
    healthy = all(item["ok"] for item in checks.values())
    data = {"home": str(ctx.home), "healthy": healthy, "checks": checks,
            "warnings": warnings}
    if not healthy:
        failed = [name for name, item in checks.items() if not item["ok"]]
        raise lib.SwarmError(
            "HOME_UNHEALTHY",
            "swarm home is unhealthy: %s (run: python scripts/init_swarm.py "
            "init --home %s)" % (", ".join(failed), ctx.home),
            lib.EXIT_NOT_FOUND,
            {"home": str(ctx.home), "failed": failed, "checks": checks,
             "warnings": warnings})
    lines = ["swarm home OK: %s" % ctx.home]
    lines.extend("warning: " + message for message in warnings)
    return lib.Result("init_swarm.check", None, data, lines)


def add_subcommands(subparsers, top):
    init = lib.add_subcommand(subparsers, "init",
                              "create the swarm home (idempotent)")
    init.add_argument("--no-input-setup", dest="no_input_setup",
                      action="store_true",
                      help="do not prompt for client input configuration")
    init.set_defaults(handler=cmd_init)
    check = lib.add_subcommand(subparsers, "check",
                               "verify the swarm home layout and schemas")
    check.set_defaults(handler=cmd_check)


def _handler(args, ctx):
    handler = getattr(args, "handler", None)
    if handler is None:
        raise lib.SwarmError("USAGE", "a subcommand is required: init|check",
                             lib.EXIT_USAGE)
    return handler(args, ctx)


def main(argv=None):
    return lib.run("init_swarm", __doc__, add_subcommands, _handler, argv)


if __name__ == "__main__":
    sys.exit(main())
