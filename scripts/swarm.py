#!/usr/bin/env python3
"""Convenience dispatcher: home, init, doctor, verify-share, status, next, version.

Commands
--------
home          print the resolved swarm home (and whether it exists)
init          alias of init_swarm.py init
doctor        environment, schema, template and import health checks
verify-share  cross-process self-test of the shared home (A16.1)
status        board summary for one or all projects
next          highest-scored claimable task (advisory, never claims)
version       print the skill version
"""

from __future__ import annotations

import importlib
import math
import os
import pathlib
import secrets
import shutil
import statistics
import subprocess
import sys
import time

# isolated-python shim: script dir is not on sys.path in AutoClaw's isolated mode
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import swarmlib as lib
import election as election_mod

SHARE_RACE_CHILD = r"""
import os, sys
mode, path = sys.argv[1], sys.argv[2]
if mode == "mkdir":
    try:
        os.mkdir(path)
    except FileExistsError:
        sys.exit(3)
    print("winner")
    sys.exit(0)
if mode == "excl":
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        sys.exit(3)
    payload = str(os.getpid()).encode("utf-8")
    os.write(fd, payload)
    os.fsync(fd)
    os.close(fd)
    print(payload.decode("utf-8"))
    sys.exit(0)
sys.exit(9)
"""

SUPPORTED_COMMANDS = [
    "init", "doctor", "status", "agents", "deadline", "session-guard",
    "duplicates", "recover", "monitor", "eval", "watchdog", "capabilities",
    "enter", "update", "search", "create", "split", "transition", "lint",
    "claim", "start", "renew", "release", "drop", "takeover",
    "submit", "verify", "reject", "ask", "answer", "cancel",
    "note", "snapshot", "read", "grep", "unfold",
    "emit", "decision", "handoff",
    "platform", "vote", "finish",
    "checkpoint", "yield", "take", "handover-status",
    "invariants", "model-check", "contract", "differential",
    "collect", "detect", "propose",
]

SCHEMA_NAMES = [
    "project", "task", "event", "claim", "delivery",
    "agent", "handoff", "decision", "pheromone", "config", "note",
    "checkpoint", "handover",
    "approval", "platform",
]
TEMPLATE_FILES = [
    "project/GOAL.md", "project/PLAN.md", "project/README.md",
    "project/.gitignore", "project/decisions/DECISION_TEMPLATE.json",
    "project/handoffs/HANDOFF_TEMPLATE.json",
    "project/research/RESEARCH_TEMPLATE.md", "task/TASK_TEMPLATE.json",
    "delivery/DELIVERY_TEMPLATE.json",
]
SCRIPT_MODULES = [
    "swarmlib", "init_swarm", "discover_project", "validate_task",
    "claim_task", "publish_event", "validate_delivery", "score_tasks",
    "board", "approval", "election",
]


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #

def cmd_home(args, ctx):
    exists = pathlib.Path(ctx.home).is_dir()
    data = {"home": str(ctx.home), "exists": exists,
            "source": ctx.home_source, "home_source": ctx.home_source,
            "hint": ctx.home_hint,
            "layout": {"lock_dir": str(ctx.home / ".lock"),
                       "projects_dir": str(ctx.home / "projects")}}
    lines = ["%s%s (from %s)"
             % (ctx.home, "" if exists else " [missing]", ctx.home_source)]
    if ctx.home_hint:
        lines.append("hint: " + ctx.home_hint)
    return lib.Result("swarm.home", None, data, lines)


def cmd_init(args, ctx):
    home = pathlib.Path(ctx.home)
    existed = home.is_dir()
    lib.ensure_home(home)
    config_path = home / "swarm.config.json"
    config_created = False
    if not config_path.is_file():
        lib.write_json(config_path, lib.DEFAULT_CONFIG)
        config_created = True
    lib.load_config(home)
    data = {"home": str(home), "created": not existed,
            "config": str(config_path), "config_created": config_created}
    lines = ["swarm home: %s%s" % (home, "" if existed else " (created)")]
    return lib.Result("swarm.init", None, data, lines)


def _probe_writable(path):
    """Probe the directory itself (P2-3 audit: do not silently probe ancestors).

    A missing home is reported as not writable: doctor must not claim a
    non-existent home is ready; ``init_swarm.py init`` creates it first.
    """
    target = pathlib.Path(path)
    if not target.is_dir():
        return False, "%s does not exist (run init_swarm.py init first)" % target
    probe = target / (".swarm-write-probe.%d.tmp" % __import__("os").getpid())
    try:
        probe.write_text("probe", encoding="utf-8")
        probe.unlink()
        return True, str(target)
    except OSError as exc:
        return False, str(exc)


SKILL_ROOTS = [
    ("~/.agents/skills/agent-swarm", "agents"),
    ("~/.claude/skills/agent-swarm", "claude"),
    ("~/.pi/agent/skills/agent-swarm", "pi"),
    ("~/.workbuddy/skills/agent-swarm", "workbuddy"),
    ("~/.dsh/skills/agent-swarm", "dsh"),
]


def _skill_copy_check():
    """检查当前运行的是不是旧副本/备份，以及其它已知副本是否与当前不一致。"""
    import hashlib
    import os
    skill_root = pathlib.Path(__file__).resolve().parent.parent
    if ".bak" in skill_root.name or "backup" in skill_root.name.lower():
        return False, ("running from a backup/old copy: %s —— 客户端不应把备份目录当技能"
                       % skill_root)
    mine = skill_root / "scripts" / "election.py"
    try:
        mine_hash = hashlib.sha256(mine.read_bytes()).hexdigest()
    except OSError:
        return False, "cannot read own election.py at %s" % mine
    stale = []
    for rel, label in SKILL_ROOTS:
        root = pathlib.Path(os.path.expanduser(rel))
        other = root / "scripts" / "election.py"
        try:
            other_hash = hashlib.sha256(other.read_bytes()).hexdigest()
        except OSError:
            continue
        if str(root.resolve()) == str(skill_root):
            continue
        if other_hash != mine_hash:
            stale.append(label)
    if stale:
        return False, ("stale skill copies differ from %s: %s —— 请同步这些副本，"
                       "否则副本会用旧逻辑写选举状态" % (skill_root, ", ".join(stale)))
    return True, "skill copies consistent (%d known roots)" % len(SKILL_ROOTS)


def cmd_doctor(args, ctx):
    checks = []

    def add(name, ok, detail=""):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        return bool(ok)

    version = "%d.%d.%d" % sys.version_info[:3]
    add("python", sys.version_info >= (3, 9),
        "Python %s (requires >= 3.9)" % version)
    try:
        home, source, hint = lib.resolve_home_detail(
            getattr(args, "home", None))
        add("home_resolution", bool(str(home)), "%s (from %s)" % (home, source))
    except lib.SwarmError as exc:
        home, source, hint = ctx.home, ctx.home_source, ctx.home_hint
        add("home_resolution", False, exc.message)
    home_exists = pathlib.Path(home).is_dir()
    add("home_exists", home_exists,
        str(home) + ("" if home_exists else " (absent; run init_swarm.py init)"))
    # A14: warn (never fail) when the home lives inside the skill directory.
    add("home_inside_skill_root", True,
        ("WARNING: " + hint) if hint else "home is outside the skill directory")
    writable, detail = _probe_writable(home)
    add("writable", writable, detail)
    schema_failures = []
    for name in SCHEMA_NAMES:
        try:
            schema = lib.load_schema(name)
            lib.validate_instance(schema, {})
        except lib.SwarmError as exc:
            schema_failures.append("%s: %s" % (name, exc.message))
    add("schemas", not schema_failures, "; ".join(schema_failures)
        or "%d schemas loaded" % len(SCHEMA_NAMES))
    missing_templates = [rel for rel in TEMPLATE_FILES
                         if not (lib.TEMPLATES_DIR / rel).is_file()]
    add("templates", not missing_templates,
        "; ".join(missing_templates) or "%d template files present"
        % len(TEMPLATE_FILES))
    import_failures = []
    for module in SCRIPT_MODULES:
        try:
            importlib.import_module(module)
        except Exception as exc:  # noqa: BLE001 - doctor reports, never crashes
            import_failures.append("%s: %s" % (module, exc))
    add("scripts_import", not import_failures,
        "; ".join(import_failures) or "%d modules import cleanly"
        % len(SCRIPT_MODULES))
    # 技能副本一致性：实测 workbuddy 把 `.bak-*` 备份目录当成技能发现并执行，
    # 用旧代码跑出没有 quorum/grace 的选举轮次（面板「竞选 3 轮」全是旧逻辑）。
    # 这里**只警告不阻断**：副本不同步是运维问题，doctor 判环境不可用会卡死
    # 一切命令（测试环境里 5 份真实副本永远和被测代码不同）。
    copy_ok, copy_detail = _skill_copy_check()
    add("skill_copy_current", True, ("WARNING: " + copy_detail) if not copy_ok else copy_detail)
    ok = all(item["ok"] for item in checks)
    data = {"ok": ok, "checks": checks, "home": str(home),
            "home_source": source, "home_hint": hint,
            "warnings": [hint] if hint else [],
            "python": version, "skill_version": lib.SKILL_VERSION}
    if not ok:
        failed = [item["name"] for item in checks if not item["ok"]]
        raise lib.SwarmError("DOCTOR_FAILED",
                             "doctor found problems: %s" % ", ".join(failed),
                             lib.EXIT_USAGE, data)
    lines = ["doctor OK: Python %s, home %s" % (version, home)]
    return lib.Result("swarm.doctor", None, data, lines)


def _run_share_race(mode, target, concurrency):
    procs = []
    for _index in range(concurrency):
        procs.append(subprocess.Popen(
            [sys.executable, "-c", SHARE_RACE_CHILD, mode, str(target)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
    winners = []
    codes = []
    for proc in procs:
        try:
            out, _err = proc.communicate(timeout=120)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            codes.append(-1)
            continue
        codes.append(proc.returncode)
        if proc.returncode == 0:
            winners.append(out.strip())
    return winners, codes


def _share_latency_samples(base, count=20):
    samples = []
    for index in range(count):
        path = base / ("lat-%d.tmp" % index)
        start = time.perf_counter()
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("x" * (index % 7 + 1))
            fh.flush()
            os.fsync(fh.fileno())
        path.read_bytes()
        path.unlink()
        samples.append((time.perf_counter() - start) * 1000.0)
    return samples


def _hardlink_check(base):
    """Review F-06: ``create_json_exclusive`` publishes with ``os.link()``.

    The self-test used to certify a shared home without testing hard links, even
    though the crash-consistency of atomic create depends on them (without
    support the library silently falls back to a direct ``O_EXCL`` write that can
    leave a partial claim/lease file behind a crash). Returns ``(ok, detail)``.
    """
    source = base / "hardlink-source.txt"
    target = base / "hardlink-target.txt"
    payload = "hardlink-probe"
    try:
        source.write_text(payload, encoding="utf-8")
    except OSError as exc:
        return False, "cannot create the hard-link probe: %s" % exc
    try:
        try:
            os.link(str(source), str(target))
        except FileExistsError:
            return False, "os.link() says the fresh probe target already exists"
        except (OSError, NotImplementedError) as exc:
            return False, (
                "hard links are not supported on this filesystem (%s); "
                "create_json_exclusive falls back to a direct O_EXCL write, so a "
                "crash mid-publish can leave a partial claim/lease file" % exc)
        try:
            content = target.read_text(encoding="utf-8")
        except OSError as exc:
            return False, "cannot read back the hard link: %s" % exc
        if content != payload:
            return False, "hard link read-back mismatch: %r" % content
        try:
            if not os.path.samefile(str(source), str(target)):
                return False, "os.path.samefile() disagrees: link is not shared"
        except OSError:
            pass  # content read-back above is the minimum certification
        return True, "os.link() supported: atomic create is crash-consistent"
    finally:
        for path in (target, source):
            try:
                path.unlink()
            except OSError:
                pass


def _verify_share(home, concurrency):
    home = pathlib.Path(home)
    parent = home / ".share-check"
    base = parent / secrets.token_hex(8)
    checks = []
    started = time.perf_counter()
    median = 0.0
    p95 = 0.0
    subsecond = False
    created_base = False

    def add(name, ok, detail, elapsed_ms):
        checks.append({"name": name, "ok": bool(ok), "detail": detail,
                       "ms": round(elapsed_ms, 2)})

    try:
        parent.mkdir(parents=True, exist_ok=True)
        base.mkdir()
        created_base = True
        target = base / "race-mkdir"
        t0 = time.perf_counter()
        winners, codes = _run_share_race("mkdir", target, concurrency)
        add("mkdir_race", len(winners) == 1 and target.is_dir(),
            "winners=%d codes=%s" % (len(winners), codes),
            (time.perf_counter() - t0) * 1000.0)

        target = base / "race-excl.txt"
        t0 = time.perf_counter()
        winners, codes = _run_share_race("excl", target, concurrency)
        disk = target.read_text(encoding="utf-8") if target.is_file() else ""
        add("o_excl_race", len(winners) == 1 and winners[0] == disk,
            "winners=%d codes=%s content_match=%s"
            % (len(winners), codes, winners[:1] == [disk]),
            (time.perf_counter() - t0) * 1000.0)

        t0 = time.perf_counter()
        hardlink_ok, hardlink_detail = _hardlink_check(base)
        add("hardlink_atomic_publish", hardlink_ok, hardlink_detail,
            (time.perf_counter() - t0) * 1000.0)

        target = base / "replace.txt"
        t0 = time.perf_counter()
        first = base / "replace.1.tmp"
        second = base / "replace.2.tmp"
        first.write_text("A", encoding="utf-8")
        os.replace(str(first), str(target))
        value_a = target.read_text(encoding="utf-8")
        second.write_text("B", encoding="utf-8")
        os.replace(str(second), str(target))
        value_b = target.read_text(encoding="utf-8")
        add("replace_atomic", value_a == "A" and value_b == "B",
            "read_back=%r/%r" % (value_a, value_b),
            (time.perf_counter() - t0) * 1000.0)

        target = base / "append.log"
        t0 = time.perf_counter()
        with open(target, "a", encoding="utf-8") as fh:
            fh.write("line1\n")
            fh.flush()
            os.fsync(fh.fileno())
        with open(target, "a", encoding="utf-8") as fh:
            fh.write("line2\n")
            fh.flush()
            os.fsync(fh.fileno())
        lines = target.read_text(encoding="utf-8").splitlines()
        add("append_visible", lines == ["line1", "line2"],
            "lines=%r" % (lines,), (time.perf_counter() - t0) * 1000.0)

        t0 = time.perf_counter()
        samples = _share_latency_samples(base, 20)
        median = statistics.median(samples)
        ordered = sorted(samples)
        p95 = ordered[min(len(ordered) - 1, max(0, int(math.ceil(0.95 * len(ordered))) - 1))]
        add("latency", True,
            "20 round-trips (write+fsync+read+unlink); median=%.2fms p95=%.2fms"
            % (median, p95), (time.perf_counter() - t0) * 1000.0)

        t0 = time.perf_counter()
        mtime_file = base / "mtime.txt"
        mtime_file.write_text("1", encoding="utf-8")
        first_mtime = mtime_file.stat().st_mtime_ns
        time.sleep(0.01)
        mtime_file.write_text("2", encoding="utf-8")
        second_mtime = mtime_file.stat().st_mtime_ns
        subsecond = first_mtime != second_mtime
        add("mtime_granularity", True,
            "sub-second mtime resolution" if subsecond
            else "coarse mtime (~1s+); lease math should not rely on sub-second mtime",
            (time.perf_counter() - t0) * 1000.0)
    except OSError as exc:
        add("setup", False, str(exc), 0.0)
    finally:
        if created_base:
            shutil.rmtree(str(base), ignore_errors=True)
        try:
            parent.rmdir()
        except OSError:
            pass

    latency_ms = {"median": round(median, 2), "p95": round(p95, 2)}
    ceil_seconds = max(1, int(math.ceil(p95 / 1000.0)))
    stale = max(120, ceil_seconds * 10)
    lease = max(300, stale * 2)
    poll = max(5, ceil_seconds * 3)
    notes = []
    if p95 > 500:
        notes.append("p95 %.0fms > 500ms/op: slow shared drive; raise "
                     "stale_lock_seconds/lease_seconds and expect lock "
                     "timeouts" % p95)
    elif p95 > 200:
        notes.append("p95 %.0fms > 200ms/op: raise stale_lock_seconds/"
                     "lease_seconds and prefer local verification" % p95)
    else:
        notes.append("low-latency share: default lock/lease settings are safe")
    if p95 > 500:
        notes.append("latency is informational: verify-share ok does not "
                     "depend on it")
    notes.append("mtime granularity: %s"
                 % ("sub-second" if subsecond else "coarse (~1s+)"))
    notes.append("run verify-share on every machine that mounts this home; "
                 "swarm.config.json overrides these recommendations")
    critical_names = ["mkdir_race", "o_excl_race", "hardlink_atomic_publish",
                      "replace_atomic", "append_visible"]
    by_name = {item["name"]: item for item in checks}
    hardlink_row = by_name.get("hardlink_atomic_publish")
    if hardlink_row is None:
        notes.append("hardlink publish: NOT tested (the self-test stopped early)")
    elif hardlink_row["ok"]:
        notes.append("hardlink publish: supported; create_json_exclusive is "
                     "crash-consistent (TempFile + os.link + O_EXCL fallback)")
    else:
        notes.append("hardlink publish: NOT supported; create_json_exclusive "
                     "silently falls back to a direct O_EXCL write (still "
                     "exclusive, but a crash mid-write can leave a partial "
                     "claim/lease file) - prefer a local filesystem or a share "
                     "with hard-link support, or accept the degraded window")
    ok = all(name in by_name and by_name[name]["ok"]
             for name in critical_names)
    return {
        "ok": ok,
        "home": str(home),
        "checks": checks,
        "latency_ms": latency_ms,
        "recommendations": {
            "stale_lock_seconds_min": stale,
            "lease_seconds_min": lease,
            "poll_interval_seconds": poll,
            "notes": notes,
        },
        "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 2),
    }


def cmd_verify_share(args, ctx):
    try:
        concurrency = int(getattr(args, "concurrency", 4) or 4)
    except (TypeError, ValueError):
        raise lib.SwarmError("USAGE", "--concurrency must be an integer >= 1",
                             lib.EXIT_USAGE)
    if concurrency < 1:
        raise lib.SwarmError("USAGE", "--concurrency must be >= 1",
                             lib.EXIT_USAGE)
    concurrency = min(concurrency, 32)
    home = pathlib.Path(ctx.home)
    try:
        home.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        data = {"ok": False, "home": str(home), "checks": [],
                "latency_ms": {"median": 0.0, "p95": 0.0},
                "recommendations": {
                    "stale_lock_seconds_min": 120,
                    "lease_seconds_min": 300,
                    "poll_interval_seconds": 5,
                    "notes": ["home is not writable: %s" % exc]}}
        raise lib.SwarmError("SHARE_UNAVAILABLE",
                             "cannot access shared home %s: %s" % (home, exc),
                             lib.EXIT_USAGE, data)
    data = _verify_share(home, concurrency)
    data.pop("elapsed_ms", None)  # exact A16.1 output shape
    if not data["ok"]:
        failed = [item["name"] for item in data["checks"] if not item["ok"]]
        raise lib.SwarmError(
            "SHARE_CHECK_FAILED",
            "shared-home self-test failed: %s" % ", ".join(failed),
            lib.EXIT_USAGE, data)
    lines = [
        "verify-share OK: %s (concurrency=%d)" % (home, concurrency),
        "latency median=%.2fms p95=%.2fms"
        % (data["latency_ms"]["median"], data["latency_ms"]["p95"]),
        "recommended stale_lock=%ss lease=%ss poll=%ss"
        % (data["recommendations"]["stale_lock_seconds_min"],
           data["recommendations"]["lease_seconds_min"],
           data["recommendations"]["poll_interval_seconds"]),
    ]
    return lib.Result("swarm.verify-share", None, data, lines)


def _scan_projects(home):
    root = pathlib.Path(home) / "projects"
    if not root.is_dir():
        return
    for child in sorted(root.iterdir()):
        if child.is_dir() and lib.PROJECT_ID_RE.match(child.name):
            path = child / "PROJECT.json"
            if path.is_file():
                try:
                    yield lib.read_json(path)
                except lib.SwarmError:
                    continue


def cmd_deadline(args, ctx):
    """A19: read, set or clear PROJECT.json policy.deadline_at.

    ``--set ISO`` / ``--clear`` are CAS writes under the ``project`` lock and
    emit one ``project.updated`` event (no new event type). Without either flag
    the command is read-only and only prints ``swarmlib.deadline_state``.
    """
    lib.require_home(ctx.home)
    project = ctx.load_project_doc(validate=True)
    pdir = ctx.pdir()
    config = ctx.config
    new_deadline = getattr(args, "deadline_at", None)
    clear = bool(getattr(args, "clear", False))
    if new_deadline is not None and clear:
        raise lib.SwarmError("USAGE", "--set and --clear are mutually exclusive",
                             lib.EXIT_USAGE)
    if new_deadline is not None:
        lib.validate_deadline(new_deadline)
    changed = False
    previous = None
    current = project
    if new_deadline is not None or clear:
        agent = ctx.require_agent()
        with lib.lock(pdir, "project", timeout=lib.lock_timeout_of(config),
                      stale_seconds=lib.stale_lock_of(config)):
            current = lib.read_json(lib.project_json_path(pdir))
            expected = getattr(args, "expect_version", None)
            if expected is None:
                expected = current.get("version")
            updated = dict(current)
            policy = dict(updated.get("policy") or {})
            previous = policy.get(lib.DEADLINE_POLICY_FIELD)
            if clear:
                if lib.DEADLINE_POLICY_FIELD in policy:
                    policy.pop(lib.DEADLINE_POLICY_FIELD)
                    changed = True
            elif previous != new_deadline:
                policy[lib.DEADLINE_POLICY_FIELD] = new_deadline
                changed = True
            if changed:
                updated["policy"] = policy
                current = lib.write_json_versioned(
                    lib.project_json_path(pdir), updated, expected)
        if changed:
            lib.emit_event(
                pdir, current["project_id"], agent, ctx.client,
                ctx.session_id, "project.updated",
                "deadline %s" % ("cleared" if clear
                                 else "set to %s" % new_deadline),
                details={"deadline_at": {
                    "from": previous,
                    "to": None if clear else new_deadline}},
                config=config)
    state = lib.deadline_state(current)
    data = {"project_id": current.get("project_id"), "deadline": state,
            "changed": changed, "previous_deadline_at": previous}
    label = ("not set" if not state["defined"]
             else "%s (phase=%s, remaining=%ss)"
             % (state["deadline_at"], state["phase"],
                state["remaining_seconds"]))
    lines = ["deadline: %s%s" % (label, " [changed]" if changed else "")]
    return lib.Result("swarm.deadline", current.get("project_id"), data, lines)


def cmd_election(args, ctx):
    """v1.12 election: status/show/platform/vote/seal/finish."""
    lib.require_home(ctx.home)
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    action = getattr(args, "election_command", None) or "status"
    config = ctx.config
    if action in ("status", "show"):
        try:
            election_mod.tick(pdir, project, ctx.agent_id or "system",
                              ctx.client or "system", ctx.session_id or "",
                              config)
        except lib.SwarmError:
            pass
        project = ctx.load_project_doc()
        data = election_mod.status_payload(pdir, project, config)
        lines = ["%s election phase=%s round=%s planner=%s"
                 % (project.get("project_id"), data.get("phase"),
                    data.get("round"), data.get("planner_client") or "-")]
        for row in data.get("platforms") or []:
            lines.append("  platform %s agent=%s score=%s tasks=%s"
                         % (row["client"], row["agent"], row["score"], row["tasks"]))
        for row in data.get("ballots") or []:
            lines.append("  vote %s -> %s" % (row["voter_client"], row["voted_for"]))
        return lib.Result("swarm.election", project.get("project_id"), data, lines)
    agent = ctx.require_agent()
    if action in ("platform", "propose"):
        path = pathlib.Path(args.file)
        if not path.is_file():
            raise lib.SwarmError("USAGE", "platform file not found: %s" % path,
                                 lib.EXIT_USAGE)
        doc = lib.read_json(path)
        written = election_mod.submit_platform(
            pdir, project, agent, ctx.client or "", ctx.session_id or "",
            doc, config)
        data = {"platform": written, "phase": election_mod.phase(
            ctx.load_project_doc())}
        return lib.Result("swarm.election.platform", project.get("project_id"),
                          data, ["platform submitted by %s" % written.get("author_client")])
    if action == "vote":
        ballot = election_mod.cast_ballot(
            pdir, project, agent, ctx.client or "", ctx.session_id or "",
            args.for_client, args.reason or "", config)
        data = {"ballot": ballot, "phase": election_mod.phase(
            ctx.load_project_doc())}
        return lib.Result("swarm.election.vote", project.get("project_id"),
                          data, ["vote cast by %s -> %s"
                                 % (ballot.get("voter_client"),
                                    ballot.get("voted_for"))])
    if action == "seal":
        election_mod.tick(pdir, project, agent, ctx.client or "",
                          ctx.session_id or "", config)
        project = ctx.load_project_doc()
        if election_mod.phase(project) not in (
                election_mod.PHASE_SEALED, election_mod.PHASE_INTEGRATING,
                election_mod.PHASE_EXECUTION):
            raise lib.SwarmError(
                "ELECTION_IN_PROGRESS",
                "campaign/vote deadline not reached yet; phase=%s"
                % election_mod.phase(project),
                lib.EXIT_CONFLICT,
                {"phase": election_mod.phase(project)})
        data = election_mod.status_payload(pdir, project, config)
        return lib.Result("swarm.election.seal", project.get("project_id"),
                          data, ["election sealed: %s" % data.get("result")])
    if action == "finish":
        sources = [item.strip() for item in (args.sources or "").split(",")
                   if item.strip()]
        absorption = None
        if getattr(args, "absorption", None):
            absorption = lib.read_json(args.absorption)
        data = election_mod.finish_integration(
            pdir, project, agent, ctx.client or "", ctx.session_id or "",
            config, plan_sources=sources or None, absorption=absorption)
        return lib.Result("swarm.election.finish", project.get("project_id"),
                          data, ["integration finished; phase=%s" % data.get("phase")])
    raise lib.SwarmError("USAGE", "unknown election command %r" % action,
                         lib.EXIT_USAGE)


def _input_smoke(args):
    """Run the deterministic input smoke inside its own throwaway home.

    The smoke owns its temp home, so this branch deliberately runs before
    ``require_home``: a bare machine without ``~/.agent-swarm`` must still be
    able to prove the input layer works.
    """
    from input import smoke as input_smoke
    report_path = getattr(args, "report", None)
    keep_home = bool(getattr(args, "keep_home", False) or report_path)
    timeout = float(getattr(args, "timeout", 60.0) or 60.0)
    report = input_smoke.run(keep_home=keep_home, timeout=timeout)
    if report_path:
        # Atomic temp+replace inside write_json: no .tmp residue on success.
        lib.write_json(pathlib.Path(report_path), report)
    stages = list(report.get("stages") or [])
    lines = ["input smoke: %s" % ("ok" if report.get("ok") else "FAILED")]
    for stage in stages:
        lines.append("%s %-24s %s"
                     % ("PASS" if stage.get("ok") else "FAIL",
                        stage.get("name"),
                        stage.get("error_code") or stage.get("state") or ""))
    lines.append("temp home: %s (%s)"
                 % (report.get("home"), report.get("cleanup")))
    if not report.get("ok"):
        failed = [str(stage.get("name")) for stage in stages
                  if not stage.get("ok")]
        details = {"failing_stage": failed[0] if failed else None,
                   "failing_stages": failed,
                   "report": report}
        if report_path:
            details["report_path"] = str(report_path)
        raise lib.SwarmError(
            "INPUT_SMOKE_FAILED",
            "input smoke failed at %s" % (", ".join(failed) or "unknown stage"),
            lib.EXIT_USAGE, details)
    data = dict(report)
    if report_path:
        data["report_path"] = str(report_path)
    return lib.Result("swarm.input.smoke", None, data, lines)


def cmd_input(args, ctx):
    """Input automation configuration/dispatch/join commands."""
    action = getattr(args, "input_command", None) or "list"
    if action == "smoke":
        return _input_smoke(args)
    from input import broker, launch_store, registry, setup as input_setup
    lib.require_home(ctx.home)
    home = pathlib.Path(ctx.home)
    if action == "setup":
        cfg = input_setup.configure(
            home, enable=getattr(args, "enable", None),
            disable=getattr(args, "disable", None),
            yes=bool(getattr(args, "yes", False)),
            force=bool(getattr(args, "force", False)),
            non_interactive=bool(getattr(args, "non_interactive", False)))
        data = {"config": str(registry.config_path(home)),
                "enabled": [cid for cid, value in (cfg.get("clients") or {}).items()
                            if isinstance(value, dict) and value.get("enabled")]}
        return lib.Result("swarm.input.setup", None, data,
                          ["input configured: %s" % data["config"]])
    if action in ("list", "status"):
        if action == "status" and getattr(args, "launch", None):
            from input import launch_store
            launch_id = args.launch
            launch = launch_store.load_launch(home, launch_id)
            rows = launch_store.read_dispatch(home, launch_id)
            data = {"launch": launch, "dispatch": rows}
            lines = ["launch %s status=%s" % (launch_id,
                                               launch.get("status"))]
            lines.extend("%s: %s" % (row.get("client_id"), row.get("state"))
                         for row in rows[-20:])
            return lib.Result("swarm.input.status", None, data, lines)
        rows = input_setup.status(home)
        data = {"clients": rows, "config": str(registry.config_path(home))}
        lines = ["%s %-14s %-7s enabled=%s"
                 % ("*" if row.get("enabled") else " ", row.get("client_id"),
                    row.get("kind"), row.get("enabled")) for row in rows]
        return lib.Result("swarm.input.list", None, data, lines)
    if action == "validate":
        cfg = registry.load_config(home)
        errors = registry.validate_config(cfg)
        if errors:
            raise lib.SwarmError("INPUT_CONFIG_INVALID",
                                 "input config has %d error(s)" % len(errors),
                                 lib.EXIT_USAGE, {"errors": errors})
        return lib.Result("swarm.input.validate", None,
                          {"config": str(registry.config_path(home)),
                           "clients": len(cfg.get("clients") or {})},
                          ["input config valid"])
    if action in ("probe", "test"):
        client_id = getattr(args, "client", None)
        if not client_id:
            raise lib.SwarmError("USAGE", "--client is required",
                                 lib.EXIT_USAGE)
        cfg = registry.load_config(home)
        data = broker.probe(home, cfg, client_id)
        return lib.Result("swarm.input.probe", None, data,
                          ["probe %s: %s" % (client_id, data.get("capability"))])
    if action == "join":
        agent = ctx.require_agent()
        launch_id = getattr(args, "launch", None)
        if not launch_id:
            raise lib.SwarmError("USAGE", "--launch is required",
                                 lib.EXIT_USAGE)
        # Input client ids include claude_code/opencode etc., which the core
        # swarm client normalizer may map to "other".  Use the raw --client for
        # the input ack; the core enter command still receives the same flag.
        input_client = (getattr(args, "client", None)
                        or getattr(ctx, "_client_flag", None)
                        or ctx.client)
        extra = []
        if getattr(args, "follow", None):
            extra.extend(["--follow", str(args.follow)])
        if getattr(args, "claim", False):
            extra.append("--claim")
        data = broker.join_launch(
            home, launch_id, agent, input_client, ctx.session_id or "",
            extra_args=extra,
            working_directory=getattr(args, "working_directory", None))
        return lib.Result("swarm.input.join", data.get("project_id"), data,
                          ["joined launch %s (workdir %s)"
                           % (launch_id, data.get("working_directory"))])
    if action == "dispatch":
        launch_id = getattr(args, "launch", None)
        if not launch_id:
            raise lib.SwarmError("USAGE", "--launch is required",
                                 lib.EXIT_USAGE)
        cfg = registry.load_config(home)
        data = broker.dispatch_launch(
            home, launch_id, cfg, dry_run=bool(getattr(args, "dry_run", False)),
            verify=not bool(getattr(args, "no_verify", False)),
            verify_timeout=getattr(args, "verify_timeout", None))
        return lib.Result("swarm.input.dispatch", None, data,
                          ["launch %s: %s" % (launch_id, data.get("status"))])
    raise lib.SwarmError("USAGE", "unknown input command %r" % action,
                         lib.EXIT_USAGE)


def cmd_launch(args, ctx):
    """Create a launch descriptor from goal and dispatch it to clients."""
    from input import broker, launch_store, registry
    lib.require_home(ctx.home)
    home = pathlib.Path(ctx.home)
    goal_file = pathlib.Path(args.goal_file)
    initiator_client = (getattr(args, "client", None)
                        or getattr(ctx, "_client_flag", None)
                        or ctx.client)
    initiator = {
        "client": initiator_client,
        "agent_id": ctx.agent_id or args.agent or "",
        "session_id": ctx.session_id or "",
    }
    targets = [item.strip() for item in (args.targets or "").split(",")
               if item.strip()]
    launch = launch_store.create_launch(
        home, goal_file, initiator, project_id=args.project,
        targets=targets or None, entry_prompt=args.entry_prompt,
        working_directory=getattr(args, "working_directory", None))
    cfg = registry.load_config(home)
    data = broker.dispatch_launch(
        home, launch["launch_id"], cfg,
        dry_run=bool(args.dry_run), verify=not bool(args.no_verify),
        verify_timeout=args.verify_timeout)
    data["launch"] = launch
    return lib.Result("swarm.launch", args.project, data,
                      ["launch %s: %s" % (launch["launch_id"],
                                          data.get("status"))])


def cmd_status(args, ctx):
    lib.require_home(ctx.home)
    config = ctx.config
    projects = []
    if ctx.project_id:
        projects = [ctx.load_project_doc()]
    else:
        projects = list(_scan_projects(ctx.home))
    rows = []
    for project in projects:
        pdir = lib.project_dir(ctx.home, project["project_id"])
        summary = lib.project_summary(pdir)
        completion = lib.completion_blockers(project, pdir)
        stalled = lib.project_is_stalled(
            project, pdir, config, open_task_count=summary["open_tasks"])
        orphaned = lib.orphaned_claims(pdir)
        # v1.4: pending human approvals are project-level, not per-task state.
        pending_approvals = lib.approval_state(pdir)["pending"]
        # v1.10: crashed multi-step commands (write-ahead intent journal).
        stale_intents = lib.list_intents(pdir)
        rows.append({
            "project_id": project.get("project_id"),
            "name": project.get("name"),
            "status": project.get("status"),
            "phase": project.get("phase"),
            "planner": project.get("planner"),
            "planner_client": project.get("planner_client"),
            "closure_owner": election_mod.closure_owner(project, pdir, config),
            "election": election_mod.status_payload(pdir, project, config),
            "misrouted_gates": election_mod.misrouted_gates(pdir, project, config),
            # v1.3 先入后出: immutable first entrant (PROJECT.json.created_by).
            "first_entrant": lib.first_entrant(project),
            "tasks": summary["tasks"],
            "tasks_by_status": summary["tasks_by_status"],
            "open_tasks": summary["open_tasks"],
            "blocked": summary["blocked"],
            "open_claims": summary["open_claims"],
            "stale_leases": summary["stale_leases"],
            "agents": summary["agents"],
            "deliveries": summary["deliveries"],
            "last_event_at": summary["last_event_at"],
            "deadline": lib.deadline_state(project),
            # v1.2: completion gate + liveness signals.
            "completion": completion,
            "stalled": stalled,
            "orphaned_claims": orphaned,
            # v1.4: approval gate summary (one question per project).
            "pending_approvals": pending_approvals,
            # v1.10: write-ahead intents that survived a crash.
            "stale_intents": [{"intent": doc.get("intent_key"),
                               "command": doc.get("command"),
                               "task_id": doc.get("task_id"),
                               "created_at": doc.get("created_at")}
                              for doc in stale_intents],
        })
    data = {
        "projects": rows,
        "count": len(rows),
        "stalled_projects": [row["project_id"] for row in rows
                             if row["stalled"]],
        "completion_ready_projects": [row["project_id"] for row in rows
                                      if row["completion"]["ready"]],
        "projects_with_stale_intents": [row["project_id"] for row in rows
                                        if row["stale_intents"]],
    }
    lines = []
    for row in rows:
        lines.append("%s  %s [%s/%s]"
                     % (row["project_id"], row["name"], row["status"],
                        row["phase"]))
        lines.append("  tasks=%d open=%d blocked=%d claims=%d agents=%d "
                     "first_entrant=%s stale=%s"
                     % (row["tasks"], row["open_tasks"], row["blocked"],
                        row["open_claims"], row["agents"],
                        row["first_entrant"] or "none",
                        ",".join(row["stale_leases"]) or "none"))
        if row["stalled"]:
            lines.append("  STALLED: open work but no live agent "
                         "(all agents stale or none registered)")
        if row["orphaned_claims"]:
            lines.append("  orphaned claims: %s"
                         % ", ".join(item["task_id"]
                                     for item in row["orphaned_claims"]))
        if row["pending_approvals"]:
            lines.append("  pending approvals: %s"
                         % ", ".join(
                             "%s%s" % (item["task_id"],
                                       "(%s)" % item["approval_id"]
                                       if item["approval_id"]
                                       else "(ask needed)")
                             for item in row["pending_approvals"]))
        if row["stale_intents"]:
            lines.append("  crashed commands (recover with "
                         "'swarm.py recover --project %s'): %s"
                         % (row["project_id"],
                            ", ".join(item["intent"]
                                      for item in row["stale_intents"])))
        if row["status"] == "active" and row["completion"]["ready"]:
            lines.append("  completion ready: close with update --status completed")
        deadline = row["deadline"]
        if deadline["defined"]:
            lines.append("  deadline=%s phase=%s remaining=%ss"
                         % (deadline["deadline_at"], deadline["phase"],
                            deadline["remaining_seconds"]))
        else:
            lines.append("  deadline=not set")
    if not lines:
        lines = ["no projects under %s" % ctx.home]
    return lib.Result("swarm.status", ctx.project_id, data, lines)


def _duplicate_metrics(home, project):
    pdir = lib.project_dir(home, project["project_id"])
    tasks = lib.all_tasks(pdir)
    completed = sum(1 for task in tasks if task.get("status") == "completed")
    return {
        "tasks": len(tasks),
        "completed": completed,
        "agents": len(lib.all_agents(pdir)),
        "live_claims": len(lib.live_claims(pdir)),
        "completion_ratio": round(completed / len(tasks), 4) if tasks else 0.0,
    }


def cmd_duplicates(args, ctx):
    """A17.5: read-only duplicate-project detector."""
    lib.require_home(ctx.home)
    try:
        threshold = float(getattr(args, "threshold", 0.9))
    except (TypeError, ValueError):
        raise lib.SwarmError("USAGE", "--threshold must be a number in [0,1]",
                             lib.EXIT_USAGE)
    if threshold < 0 or threshold > 1:
        raise lib.SwarmError("USAGE", "--threshold must be in [0,1]",
                             lib.EXIT_USAGE)
    projects = [project for project in _scan_projects(ctx.home)
                if project.get("status") != "archived"]
    goals = [(project.get("goal") or {}).get("statement") or ""
             for project in projects]
    normalized = [lib.normalize_goal(goal) for goal in goals]
    parent = list(range(len(projects)))

    def find(index):
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(left, right):
        root_left, root_right = find(left), find(right)
        if root_left != root_right:
            parent[root_right] = root_left

    for left in range(len(projects)):
        for right in range(left + 1, len(projects)):
            if normalized[left] == normalized[right]:
                union(left, right)
                continue
            # v1.10: the same product described with different text (short task
            # line vs full prompt) shares a numeric product code; that is one
            # swarm work and must surface as a duplicate group.
            if lib.goal_product_codes(goals[left]) & lib.goal_product_codes(goals[right]):
                union(left, right)
                continue
            if lib.goal_similarity(goals[left], goals[right]) >= threshold:
                union(left, right)

    buckets = {}
    for index in range(len(projects)):
        buckets.setdefault(find(index), []).append(index)

    groups = []
    metrics_cache = {}
    for indexes in buckets.values():
        if len(indexes) < 2:
            continue
        entries = []
        for index in indexes:
            project = projects[index]
            metrics = metrics_cache.setdefault(
                index, _duplicate_metrics(ctx.home, project))
            entries.append({
                "project_id": project.get("project_id"),
                "status": project.get("status"),
                "created_at": project.get("created_at"),
                "updated_at": project.get("updated_at"),
                "tasks": metrics["tasks"],
                "live_claims": metrics["live_claims"],
                "agents": metrics["agents"],
                "completion_ratio": metrics["completion_ratio"],
            })
        canonical_index = max(
            indexes,
            key=lambda idx: (
                metrics_cache.setdefault(
                    idx, _duplicate_metrics(ctx.home, projects[idx]))["completed"],
                metrics_cache[idx]["tasks"],
                metrics_cache[idx]["agents"],
                projects[idx].get("updated_at") or "",
            ))
        canonical = projects[canonical_index]
        metrics = metrics_cache[canonical_index]
        reason = ("most completed tasks (%d), most tasks (%d), most agents (%d), "
                  "newest updated_at %s"
                  % (metrics["completed"], metrics["tasks"],
                     metrics["agents"], canonical.get("updated_at")))
        group_goal = (canonical.get("goal") or {}).get("statement") or ""
        entries.sort(key=lambda item: item["project_id"] or "")
        groups.append({
            "goal_key": canonical.get("goal_key") or lib.goal_key(group_goal),
            "goal": group_goal,
            "projects": entries,
            "suggested_canonical": canonical.get("project_id"),
            "reason": reason,
        })
    groups.sort(key=lambda group: (group["goal_key"],
                                   group["suggested_canonical"] or ""))
    data = {"groups": groups}
    lines = []
    for group in groups:
        lines.append("duplicate group %s -> canonical %s"
                     % (group["goal_key"], group["suggested_canonical"]))
        for entry in group["projects"]:
            lines.append("  %s status=%s tasks=%s agents=%s ratio=%.2f"
                         % (entry["project_id"], entry["status"],
                            entry["tasks"], entry["agents"],
                            entry["completion_ratio"]))
    if not lines:
        lines = ["no duplicate projects at threshold %.2f" % threshold]
    return lib.Result("swarm.duplicates", None, data, lines)


def _session_guard_ready_tasks(pdir):
    """Tasks that are ready, unclaimed and dependency-satisfied (ids only)."""
    tasks = lib.all_tasks(pdir)
    tasks_by_id = lib.read_profile_tasks(tasks)
    ready = []
    for task in tasks:
        task_id = task.get("task_id")
        if task.get("status") != "ready" or task.get("claim") is not None:
            continue
        if lib.claim_path(pdir, task_id).is_file():
            continue
        ok, _problems = lib.task_deps_satisfied(pdir, task, tasks_by_id)
        if not ok:
            continue
        ready.append(task_id)
    return sorted(item for item in ready if item)


def cmd_session_guard(args, ctx):
    """v1.2/v1.3: may this client end its session without stranding the swarm?

    ``may_end`` is true only for completed/archived projects. Every other state
    keeps the client alive: finishing early is what left real projects stuck
    with live claims and open tasks.

    v1.3 first-in-last-out: the project's first entrant (immutable
    ``PROJECT.json.created_by``) must be the LAST client to leave. Even on a
    completed project ``may_end`` stays false while the first entrant still has
    other active (non-stale) peers; ``--force`` allows the first entrant to end
    early anyway (it only relaxes this wait - no project state is written).
    ``--assert`` turns any ``may_end=false`` into exit 5 SESSION_NOT_SAFE.
    """
    lib.require_home(ctx.home)
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    agent = ctx.agent_id
    project_id = project["project_id"]
    status = project.get("status")
    completion = lib.completion_blockers(project, pdir)
    orphaned = lib.orphaned_claims(pdir)
    tasks = lib.all_tasks(pdir)
    counts = lib.count_tasks_by_status(tasks)
    open_ids = sorted(task.get("task_id") for task in tasks
                      if task.get("status") not in lib.TERMINAL_TASK_STATUSES)
    now = lib.now_utc()
    my_live_claims = []
    if agent:
        for claim in lib.live_claims(pdir):
            if claim.get("agent_id") != agent:
                continue
            my_live_claims.append({
                "task_id": claim.get("task_id"),
                "lease_until": claim.get("lease_until"),
                "expired": lib.claim_is_expired(claim, now),
            })
        my_live_claims.sort(key=lambda item: item.get("task_id") or "")
    ready_tasks = _session_guard_ready_tasks(pdir)
    pending_verification = [
        {"delivery_id": doc.get("delivery_id"), "task_id": doc.get("task_id")}
        for doc in lib.all_deliveries(pdir)
        if doc.get("status") == "submitted"]
    pending_verification.sort(key=lambda item: item.get("delivery_id") or "")
    takeover_ready = [row["task_id"] for row in orphaned if row.get("task_id")]
    # v1.4 approval gate: one shared user question per project. The rows below
    # tell every client who is asking, so nobody asks the user again.
    approval_state = lib.approval_state(pdir, now)
    active_approval = approval_state["active"]
    pending_approvals = []
    if active_approval is not None:
        pending_approvals.append({
            "kind": "active",
            "approval_id": active_approval.get("approval_id"),
            "tasks": list(active_approval.get("tasks") or []),
            "requester_agent": active_approval.get("requester_agent"),
            "client": active_approval.get("client"),
            "asked_at": active_approval.get("asked_at"),
            "expires_at": active_approval.get("expires_at"),
            "summary": active_approval.get("summary"),
        })
    for row in approval_state["pending"]:
        pending_approvals.append(dict(row, kind="task"))
    # v1.3 先入后出: created_by remains the immutable first entrant for audit.
    # v1.12: the last-exit hold-back uses closure_owner (defaults to created_by,
    # moves with a dead planner without rewriting planning).
    first_entrant = lib.first_entrant(project)
    closure_owner = election_mod.closure_owner(project, pdir, ctx.config, now)
    is_first = lib.is_first_entrant(project, agent)
    is_closure = bool(agent and closure_owner == agent)
    peers = lib.active_peers(pdir, agent, ctx.config, now) if agent else []
    force = bool(getattr(args, "force", False))
    base_may_end = status in ("completed", "archived")
    owner_blocked = bool(base_may_end and is_closure and peers and not force)
    forced_owner_exit = bool(base_may_end and is_closure and peers and force)
    may_end = bool(base_may_end and not owner_blocked)

    next_actions = []
    if status == "completed":
        next_actions.append("项目已完成：结束并报告")
    elif status == "archived":
        next_actions.append("项目已归档：结束并报告")
    elif status == "paused":
        next_actions.append("项目已暂停：不要结束会话，等用户 update --status active")
    else:
        live_mine = [item["task_id"] for item in my_live_claims
                     if not item["expired"]]
        if len(live_mine) == 1:
            next_actions.append("你有活认领 %s：先 submit 或 handoff+release"
                                % live_mine[0])
        elif len(live_mine) > 1:
            next_actions.append("你有 %d 个活认领 %s：先 submit 或 handoff+release"
                                % (len(live_mine), "、".join(live_mine)))
        expired_mine = [item["task_id"] for item in my_live_claims
                        if item["expired"]]
        if expired_mine:
            next_actions.append("你有过期认领 %s：按 recovery 接管或释放"
                                % "、".join(expired_mine))
        if pending_verification:
            next_actions.append("有 %d 个待验收交付：verify 或 reject 后再结束"
                                % len(pending_verification))
        if orphaned:
            next_actions.append("有 %d 个过期认领：按 recovery 接管或释放"
                                % len(orphaned))
        if ready_tasks:
            next_actions.append("有可做任务 %s：enter --claim 认领"
                                % "、".join(ready_tasks[:5]))
        if open_ids:
            next_actions.append("项目未完成：继续 enter --follow/认领可做任务，"
                                "不要结束会话")
        else:
            next_actions.append("项目无开放任务：完成门已就绪，执行 "
                                "update --status completed 收尾")
    # v1.4 approval gate: one shared user question per project. v1.5: the
    # question is owned by the claimant of the approval task, so everybody else
    # must wait (no duplicate ask) and unclaimed gates must be claimed first.
    if active_approval is not None:
        requester = active_approval.get("requester_agent")
        if agent and requester == agent:
            next_actions.append(
                "你是审批 %s 的提问者（tasks %s，expires %s）：向用户要答复后运行 "
                "approval.py answer --task %s --decision approve|reject --by "
                "\"user:<id>\"（用户在其他客户端答复时加 --relay；若认领已过期先 "
                "claim 回来）"
                % (active_approval.get("approval_id"),
                   "、".join(active_approval.get("tasks") or []),
                   active_approval.get("expires_at"),
                   (active_approval.get("tasks") or ["<task>"])[0]))
        else:
            next_actions.append(
                "审批 %s 已由 %s 在问用户（tasks %s，expires %s）：等它收集用户答复，"
                "不要重复问用户"
                % (active_approval.get("approval_id"), requester,
                   "、".join(active_approval.get("tasks") or []),
                   active_approval.get("expires_at")))
    elif approval_state["pending"]:
        mine = [row for row in approval_state["pending"]
                if row.get("claimed_by") == agent]
        others = [row for row in approval_state["pending"]
                  if row.get("claimed_by") and row.get("claimed_by") != agent]
        unclaimed = [row for row in approval_state["pending"]
                     if not row.get("claim_live")]
        if mine:
            next_actions.append(
                "你是审批任务 %s 的 claim holder：运行 approval.py ask --task %s "
                "[--also T-xxx,...]（同链路多个审批合并成一次提问）再问用户"
                % ("、".join(row["task_id"] for row in mine), mine[0]["task_id"]))
        if others:
            next_actions.append(
                "审批任务 %s 已由 %s 领取：等它处理/问用户，不要重复问用户"
                % ("、".join(row["task_id"] for row in others),
                   "、".join(sorted({row["claimed_by"] for row in others}))))
        if unclaimed:
            next_actions.append(
                "审批任务 %s 还没有 owner：先 claim_task.py claim（原子归属），"
                "再由 claim 者 approval.py ask，不要没认领就去问用户"
                % "、".join(row["task_id"] for row in unclaimed))
    if owner_blocked:
        next_actions.append(
            "你是首个入群者（owner），必须最后退出：等以下客户端退出/静默后再结束："
            "%s（active_peers）；确认它们不会回来时可加 --force 提前收口并报告"
            % "、".join(peer["agent_id"] for peer in peers))
    elif forced_owner_exit:
        next_actions.append(
            "你以 --force 提前结束 owner 的等待：仍有活跃客户端 %s（active_peers），"
            "请在报告中说明你未等它们退出" % "、".join(
                peer["agent_id"] for peer in peers))
    if may_end:
        notice = ("项目已完成：可以结束会话并报告。" if status == "completed"
                  else "项目已归档：可以结束会话。")
        if forced_owner_exit:
            notice = ("owner 提前退出被强制允许（--force）：你是首个入群者，"
                      "但仍有活跃客户端 %s。请在报告中说明你未等它们退出。"
                      % "、".join(peer["agent_id"] for peer in peers))
    elif owner_blocked:
        notice = ("项目已完成（%s），但你是首个入群者（owner）：必须最后退出，"
                  "仍有 %d 个活跃客户端（%s）未退出/未静默。"
                  % (status, len(peers),
                     "、".join(peer["agent_id"] for peer in peers)))
    else:
        notice = ("项目未完成（%d 个开放任务、%d 个活认领、%d 个待验交付）："
                  "不能结束会话。"
                  % (len(open_ids), completion["counts"]["live_claims"],
                     completion["counts"]["pending_deliveries"]))
    data = {
        "may_end": may_end,
        "project_id": project_id,
        "project_status": status,
        "phase": project.get("phase"),
        "agent_id": agent,
        "first_entrant": first_entrant,
        "is_first_entrant": is_first,
        "closure_owner": closure_owner,
        "is_closure_owner": is_closure,
        "planner": project.get("planner"),
        "planner_client": project.get("planner_client"),
        "election": election_mod.status_payload(pdir, project, ctx.config),
        "active_peers": peers,
        "my_live_claims": my_live_claims,
        "open_tasks": {
            "count": len(open_ids),
            "by_status": {name: value for name, value in counts.items()
                          if name not in lib.TERMINAL_TASK_STATUSES and value},
            "ids": open_ids,
        },
        "ready_tasks": ready_tasks,
        "pending_verification": pending_verification,
        "takeover_ready": takeover_ready,
        "orphaned_claims": orphaned,
        "completion": completion,
        # v1.4: the project's single unanswered user question + every
        # needs_approval task (who is asking, until when, what is covered).
        "pending_approvals": pending_approvals,
        "next_actions": next_actions,
        "notice": notice,
    }
    lines = [
        "%s [%s/%s] may_end=%s"
        % (project_id, status, project.get("phase"), may_end),
        "open_tasks=%d ready=%d my_live_claims=%d pending_verification=%d "
        "orphaned_claims=%d"
        % (len(open_ids), len(ready_tasks), len(my_live_claims),
           len(pending_verification), len(orphaned)),
        "first_entrant=%s is_first_entrant=%s active_peers=%s"
        % (first_entrant or "none", is_first,
           "、".join(peer["agent_id"] for peer in peers) or "none"),
        "notice: %s" % notice,
    ]
    lines.extend("next: %s" % item for item in next_actions)
    if getattr(args, "assert_safe", False) and not may_end:
        raise lib.SwarmError(
            "SESSION_NOT_SAFE",
            "client cannot end its session: project %s is still %s; %s"
            % (project_id, status, "；".join(next_actions)),
            lib.EXIT_POLICY, data)
    return lib.Result("swarm.session-guard", project_id, data, lines)


def cmd_recover(args, ctx):
    """v1.10: resolve write-ahead intents left behind by crashed commands.

    ``.pending/*.json`` marks a multi-step command (split, delivery submit)
    that died between its side effects and its completing CAS. For each
    intent: when the task reached the expected post-state the command simply
    missed its own cleanup and only the journal entry is cleared; otherwise
    the files it listed are provably unreferenced orphans and are removed.
    Read-only projects are untouched (nothing mutates during recovery except
    the internal ``.pending`` entries themselves), so any agent may run it;
    ``swarm.py status`` points at this command when intents survive.
    """
    lib.require_home(ctx.home)
    if ctx.project_id:
        projects = [ctx.load_project_doc()]
    else:
        projects = list(_scan_projects(ctx.home))
    results = []
    for project in projects:
        pdir = lib.project_dir(ctx.home, project["project_id"])
        report = lib.recover_intents(pdir)
        if (report["cleared"] or report["rolled_back"] or report["reported"]):
            results.append({"project_id": project["project_id"], **report})
    data = {"projects": results, "count": len(results)}
    lines = []
    for item in results:
        lines.append("%s: cleared=%d rolled_back=%d reported=%d"
                     % (item["project_id"], item["cleared"],
                        item["rolled_back"], item["reported"]))
        for action in item["actions"]:
            if action.get("files_removed"):
                lines.append("  %s removed orphan files: %s"
                             % (action["intent"],
                                ", ".join(action["files_removed"])))
            elif action.get("action") == "reported":
                lines.append("  %s survived without file list; inspect "
                             ".pending manually" % action["intent"])
    if not lines:
        lines = ["no crashed commands found (no .pending intents)"]
    return lib.Result("swarm.recover", ctx.project_id, data, lines)


def cmd_refresh_readiness(args, ctx):
    """v1.16: promote ``proposed`` tasks whose dependencies are all completed.

    The claim market only admits ``ready``/``needs_approval`` tasks, but
    nothing promoted ``proposed`` tasks after their dependencies finished, so
    a planner that authored the whole graph up-front left every downstream
    task permanently unclaimable and all agents but one idle. This command is
    the missing readiness sweep; the host controller runs it every tick.
    """
    lib.require_home(ctx.home)
    if ctx.project_id:
        projects = [ctx.load_project_doc()]
    else:
        projects = list(_scan_projects(ctx.home))
    results = []
    for project in projects:
        if (project.get("status") in ("completed", "archived")):
            continue
        pdir = lib.project_dir(ctx.home, project["project_id"])
        report = lib.promote_ready_tasks(
            pdir, project, ctx.agent_id or "A-host-controller", ctx.client,
            ctx.session_id, ctx.config, dry_run=bool(args.dry_run))
        if report["promoted"] or report["bottlenecks"]:
            results.append({"project_id": project["project_id"], **report})
    data = {"projects": results, "count": len(results),
            "promoted_total": sum(len(r["promoted"]) for r in results)}
    lines = []
    for item in results:
        if item["promoted"]:
            lines.append("%s: promoted %s"
                         % (item["project_id"],
                            ", ".join(item["promoted"])))
        for b in item["bottlenecks"]:
            lines.append("  bottleneck %s (%s) blocks %d task(s): %s"
                         % (b["task_id"], b["status"], b["blocks"],
                            ", ".join(b["blocked_tasks"])))
    if not lines:
        lines = ["no proposed task is unblocked; nothing to promote"]
    return lib.Result("swarm.refresh-readiness", ctx.project_id, data, lines)


def cmd_agents(args, ctx):
    """A18.2: read-only agent roster with per-client capacity accounting."""
    lib.require_home(ctx.home)
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    config = ctx.config
    agents = []
    clients = set()
    for doc in sorted(lib.all_agents(pdir),
                      key=lambda item: item.get("agent_id") or ""):
        metadata = doc.get("metadata") or {}
        client = doc.get("client")
        clients.add(client)
        agents.append({
            "agent_id": doc.get("agent_id"),
            "client": client,
            "role": lib.agent_role(doc),
            "parent_agent": metadata.get("parent_agent"),
            "status": doc.get("status"),
            "last_seen": doc.get("last_seen"),
            "stale": lib.agent_is_stale(doc, config),
            "current_tasks": doc.get("current_tasks") or [],
            "max_concurrency": doc.get("max_concurrency"),
        })
    client_rows = [lib.client_agent_stats(pdir, client, config)
                   for client in sorted(item for item in clients if item)]
    data = {"agents": agents, "clients": client_rows}
    lines = ["%s agents=%d" % (project.get("project_id"), len(agents))]
    for row in agents:
        lines.append("  %s client=%s role=%s parent=%s stale=%s tasks=%s"
                     % (row["agent_id"], row["client"], row["role"],
                        row["parent_agent"], row["stale"],
                        ",".join(row["current_tasks"]) or "-"))
    for row in client_rows:
        lines.append("client %s: %d/%d active, slots_free=%d"
                     % (row["client"], row["active"], row["capacity"],
                        row["slots_free"]))
    return lib.Result("swarm.agents", project.get("project_id"), data, lines)


def cmd_next(args, ctx):
    agent = ctx.require_agent()
    project = ctx.load_project_doc()
    pdir = ctx.pdir()
    config = ctx.config
    agent_doc = lib.read_agent(pdir, agent) or {
        "agent_id": agent, "capabilities": [], "max_concurrency": 1,
        "current_tasks": [],
    }
    tasks_by_id = lib.read_profile_tasks(lib.all_tasks(pdir))
    signals = lib.all_pheromone_signals(pdir)
    candidates = []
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
        score = lib.score_task(task, agent_doc, project, config, signals)
        candidates.append({
            "task_id": task.get("task_id"),
            "title": task.get("title"),
            "type": task.get("type"),
            "priority": task.get("priority"),
            "estimated_cost": task.get("estimated_cost"),
            "capability_coverage": score["capability_coverage"],
            "components": score["components"],
            "pheromone_boost": score["pheromone_boost"],
            "final": score["final"],
            "exploration_pick": lib.is_exploration_candidate(
                task, score["components"]),
        })
    candidates.sort(key=lambda item: item["final"], reverse=True)
    top = candidates[0] if candidates else None
    data = {
        "project_id": project["project_id"],
        "agent_id": agent,
        "phase": project.get("phase"),
        "phase_ratio": round(lib.exploration_ratio(project, config), 6),
        "claimable_count": len(candidates),
        "task_id": top["task_id"] if top else None,
        "task": top,
        "candidates": candidates[:5],
    }
    if top is None:
        lines = ["no claimable task for %s" % agent]
    else:
        lines = ["next for %s: %s (final=%+.3f) %s"
                 % (agent, top["task_id"], top["final"], top["title"])]
    return lib.Result("swarm.next", project["project_id"], data, lines)


def cmd_enter(args, ctx):
    """Thin alias of ``discover_project.py enter`` (A15.2)."""
    import discover_project as discover_mod

    result = discover_mod.cmd_enter(args, ctx)
    result.command = "swarm.enter"
    return result


def cmd_version(args, ctx):
    label = "agent-swarm %s" % lib.SKILL_VERSION
    data = {"version": label, "skill_version": lib.SKILL_VERSION}
    return lib.Result("swarm.version", None, data, [label])


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

CONTRACT_VERSION = 1
CONSOLE_FEATURES = {
    "trace_id": True,
    "cwd_in_join": True,
    "checkpoint": True,
    "handover": True,
    "watchdog": True,
    "verify_tools": ["invariants", "model-check", "contract", "differential"],
    "distribute": "plugin",  # v2: the console owns client-skill distribution
    "input": "plugin",       # v2: the console owns injection
}


def cmd_capabilities(args, ctx):
    """What this skill version promises to a console, and what it does not."""
    data = {
        "skill_version": lib.SKILL_VERSION,
        "contract_version": CONTRACT_VERSION,
        "commands": sorted(SUPPORTED_COMMANDS),
        "features": dict(CONSOLE_FEATURES),
        "schemas": sorted(name for name in SCHEMA_NAMES),
        "exit_codes": {"ok": 0, "usage": lib.EXIT_USAGE,
                       "conflict": lib.EXIT_CONFLICT,
                       "not_found": lib.EXIT_NOT_FOUND,
                       "policy": lib.EXIT_POLICY,
                       "internal": lib.EXIT_INTERNAL},
    }
    return lib.Result("swarm.capabilities", None, data,
                      ["agent-swarm %s (contract %d)"
                       % (lib.SKILL_VERSION, CONTRACT_VERSION)])


def cmd_watchdog(args, ctx):
    """v1.14: yield tasks whose holder stopped checkpointing.

    An Agent whose LLM hit a rate limit or ran out of balance cannot report its
    own failure - it is that LLM. This watchdog is the external observer: any
    live claim whose checkpoint is older than ``checkpoint_stale_seconds`` is
    handed back to the pool (``yielded_by=system:watchdog``) with the resume
    bundle the previous holder left behind.
    """
    lib.require_home(ctx.home)
    config = ctx.config
    if ctx.project_id:
        projects = [ctx.load_project_doc()]
    else:
        projects = list(_scan_projects(ctx.home))
    interval = float(getattr(args, "interval", 0) or 0)
    loop = interval > 0 and not getattr(args, "once", False)
    rounds = []
    try:
        while True:
            rows = []
            yielded = 0
            for project in projects:
                if project.get("status") and project["status"] != "active":
                    continue
                pdir = lib.project_dir(ctx.home, project["project_id"])
                try:
                    row = lib.watchdog_scan(
                        pdir, project, config,
                        dry_run=bool(getattr(args, "dry_run", False)),
                        stale_seconds=getattr(args, "stale_seconds", None))
                except lib.SwarmError as error:
                    row = {"project_id": project.get("project_id"),
                           "error": {"code": error.code,
                                     "message": error.message}}
                yielded += len([item for item in row.get("actions") or []
                                if item.get("action") == "yielded"])
                rows.append(row)
            rounds = rows
            if not loop:
                break
            sys.stderr.write("watchdog: %d yielded; sleeping %ss\n"
                             % (yielded, interval))
            sys.stderr.flush()
            time.sleep(interval)
    except KeyboardInterrupt:  # pragma: no cover - long running mode only
        pass
    actions = [action for row in rounds for action in row.get("actions") or []]
    data = {"projects": rounds,
            "checked": sum(row.get("checked") or 0 for row in rounds),
            "yielded": len([item for item in actions
                            if item.get("action") == "yielded"]),
            "would_yield": len([item for item in actions
                                if item.get("action") == "would-yield"]),
            "dry_run": bool(getattr(args, "dry_run", False))}
    lines = ["watchdog: %d claim(s) checked, %d yielded"
             % (data["checked"], data["yielded"])]
    for row in rounds:
        for action in row.get("actions") or []:
            lines.append("%s %s agent=%s ckpt_age=%ss"
                         % (action.get("action"), action.get("task_id"),
                            action.get("agent_id"),
                            action.get("checkpoint_age_seconds")))
    return lib.Result("swarm.watchdog", ctx.project_id, data, lines)


def add_subcommands(subparsers, top):
    import discover_project as discover_mod

    home = lib.add_subcommand(subparsers, "home", "print the resolved home")
    home.set_defaults(handler=cmd_home)
    init = lib.add_subcommand(subparsers, "init", "create the swarm home")
    init.set_defaults(handler=cmd_init)
    doctor = lib.add_subcommand(subparsers, "doctor", "environment health checks")
    doctor.set_defaults(handler=cmd_doctor)
    enter = lib.add_subcommand(subparsers, "enter",
                               "alias of discover_project.py enter")
    discover_mod.add_enter_arguments(enter)
    enter.set_defaults(handler=cmd_enter)
    verify_share = lib.add_subcommand(
        subparsers, "verify-share",
        "cross-process self-test of the shared home (A16.1)")
    verify_share.add_argument("--concurrency", type=int, default=4)
    verify_share.set_defaults(handler=cmd_verify_share)
    duplicates = lib.add_subcommand(
        subparsers, "duplicates", "detect duplicate projects (A17.5)")
    duplicates.add_argument("--threshold", type=float, default=0.9)
    duplicates.set_defaults(handler=cmd_duplicates)
    agents = lib.add_subcommand(subparsers, "agents",
                                "agent roster + per-client capacity (A18.2)")
    agents.set_defaults(handler=cmd_agents)
    election = lib.add_subcommand(
        subparsers, "election",
        "campaign/platform/vote/seal/finish (v1.12 pre-planning election)")
    election_sub = election.add_subparsers(dest="election_command")
    el_status = election_sub.add_parser("status", parents=[lib.common_parent_parser()], help="election status")
    el_status.set_defaults(handler=cmd_election)
    el_show = election_sub.add_parser("show", parents=[lib.common_parent_parser()], help="alias of status")
    el_show.set_defaults(handler=cmd_election)
    el_platform = election_sub.add_parser("platform", parents=[lib.common_parent_parser()], help="submit/update a platform")
    el_platform.add_argument("--file", required=True)
    el_platform.set_defaults(handler=cmd_election)
    el_propose = election_sub.add_parser("propose", parents=[lib.common_parent_parser()], help="alias of platform")
    el_propose.add_argument("--file", required=True)
    el_propose.set_defaults(handler=cmd_election)
    el_vote = election_sub.add_parser("vote", parents=[lib.common_parent_parser()], help="cast one vote")
    el_vote.add_argument("--for", dest="for_client", required=True)
    el_vote.add_argument("--reason", default="")
    el_vote.set_defaults(handler=cmd_election)
    el_seal = election_sub.add_parser("seal", parents=[lib.common_parent_parser()], help="seal if deadlines passed")
    el_seal.set_defaults(handler=cmd_election)
    el_finish = election_sub.add_parser("finish", parents=[lib.common_parent_parser()], help="finish plan integration")
    el_finish.add_argument("--sources", default="")
    el_finish.add_argument("--absorption")
    el_finish.set_defaults(handler=cmd_election)
    election.set_defaults(handler=cmd_election)
    launch = lib.add_subcommand(
        subparsers, "launch",
        "one-input launch: create launch descriptor and dispatch to clients")
    launch.add_argument("--goal-file", dest="goal_file", required=True)
    launch.add_argument("--working-directory", dest="working_directory",
                        help="project/client working directory (default: cwd)")
    launch.add_argument("--targets", default="")
    launch.add_argument("--entry-prompt", dest="entry_prompt")
    launch.add_argument("--dry-run", dest="dry_run", action="store_true")
    launch.add_argument("--no-verify", dest="no_verify", action="store_true")
    launch.add_argument("--verify-timeout", dest="verify_timeout", type=float)
    launch.set_defaults(handler=cmd_launch)

    input_cmd = lib.add_subcommand(
        subparsers, "input",
        "input automation setup, client probe, launch dispatch, join")
    input_sub = input_cmd.add_subparsers(dest="input_command")
    in_setup = input_sub.add_parser("setup", parents=[lib.common_parent_parser()],
                                    help="configure enabled clients")
    in_setup.add_argument("--enable")
    in_setup.add_argument("--disable")
    in_setup.add_argument("--yes", action="store_true")
    in_setup.add_argument("--force", action="store_true")
    in_setup.add_argument("--non-interactive", dest="non_interactive",
                          action="store_true")
    in_setup.set_defaults(handler=cmd_input)
    in_list = input_sub.add_parser("list", parents=[lib.common_parent_parser()],
                                   help="list configured clients")
    in_list.set_defaults(handler=cmd_input)
    in_status = input_sub.add_parser("status", parents=[lib.common_parent_parser()],
                                     help="list configured clients or inspect a launch")
    in_status.add_argument("--launch")
    in_status.set_defaults(handler=cmd_input)
    in_validate = input_sub.add_parser("validate", parents=[lib.common_parent_parser()],
                                       help="validate input config")
    in_validate.set_defaults(handler=cmd_input)
    in_probe = input_sub.add_parser("probe", parents=[lib.common_parent_parser()],
                                    help="probe one client window/command")
    in_probe.set_defaults(handler=cmd_input)
    in_test = input_sub.add_parser("test", parents=[lib.common_parent_parser()],
                                   help="alias of probe")
    in_test.set_defaults(handler=cmd_input)
    in_join = input_sub.add_parser("join", parents=[lib.common_parent_parser()],
                                   help="join a launch from its goal file")
    in_join.add_argument("--launch", required=True)
    in_join.add_argument("--working-directory", dest="working_directory",
                         help="must match the launch working directory")
    in_join.add_argument("--follow", type=float, default=0.0)
    in_join.add_argument("--claim", action="store_true")
    in_join.set_defaults(handler=cmd_input)
    in_dispatch = input_sub.add_parser("dispatch", parents=[lib.common_parent_parser()],
                                       help="re-dispatch an existing launch")
    in_dispatch.add_argument("--launch", required=True)
    in_dispatch.add_argument("--dry-run", dest="dry_run", action="store_true")
    in_dispatch.add_argument("--no-verify", dest="no_verify", action="store_true")
    in_dispatch.add_argument("--verify-timeout", dest="verify_timeout", type=float)
    in_dispatch.set_defaults(handler=cmd_input)
    in_smoke = input_sub.add_parser(
        "smoke", parents=[lib.common_parent_parser()],
        help="run the deterministic input automation smoke")
    in_smoke.add_argument("--keep-home", dest="keep_home",
                          action="store_true",
                          help="keep the throwaway temp home for inspection")
    in_smoke.add_argument("--report",
                          help="write the JSON report to this path")
    in_smoke.add_argument("--timeout", type=float, default=60.0,
                          help="per-stage timeout in seconds (default 60)")
    in_smoke.set_defaults(handler=cmd_input)
    input_cmd.set_defaults(handler=cmd_input)
    capabilities = lib.add_subcommand(
        subparsers, "capabilities",
        "v1.15: machine-readable contract for the console plugin")
    capabilities.set_defaults(handler=cmd_capabilities)

    status = lib.add_subcommand(subparsers, "status", "board summary")
    status.set_defaults(handler=cmd_status)

    watchdog = lib.add_subcommand(
        subparsers, "watchdog",
        "v1.14: yield tasks whose holder stopped checkpointing")
    watchdog.add_argument("--dry-run", dest="dry_run", action="store_true")
    watchdog.add_argument("--interval", type=float, default=0.0,
                          help="seconds between scans (0 = single pass)")
    watchdog.add_argument("--once", action="store_true",
                          help="single pass even with --interval")
    watchdog.add_argument("--stale-seconds", dest="stale_seconds", type=int,
                          help="override checkpoint_stale_seconds")
    watchdog.set_defaults(handler=cmd_watchdog)
    recover = lib.add_subcommand(
        subparsers, "recover",
        "resolve crashed multi-step commands (.pending intents, v1.10)")
    recover.set_defaults(handler=cmd_recover)
    refresh = lib.add_subcommand(
        subparsers, "refresh-readiness",
        "promote proposed tasks whose dependencies are all completed (v1.16)")
    refresh.add_argument("--dry-run", dest="dry_run", action="store_true",
                         help="report what would be promoted, change nothing")
    refresh.set_defaults(handler=cmd_refresh_readiness)
    guard = lib.add_subcommand(
        subparsers, "session-guard",
        "may this client end its session? (v1.3: first entrant leaves last)")
    guard.add_argument("--assert", dest="assert_safe", action="store_true",
                       help="exit 5 SESSION_NOT_SAFE when may_end is false")
    guard.add_argument("--force", action="store_true",
                       help="first entrant only: exit early without waiting for "
                            "active peers (no project state is written)")
    guard.set_defaults(handler=cmd_session_guard)
    deadline = lib.add_subcommand(
        subparsers, "deadline",
        "show or set PROJECT.json policy.deadline_at (A19)")
    mode = deadline.add_mutually_exclusive_group()
    mode.add_argument("--set", dest="deadline_at", metavar="ISO",
                      help="set the deadline (YYYY-MM-DDTHH:MM:SSZ, UTC)")
    mode.add_argument("--clear", action="store_true",
                      help="remove the deadline (restores the no-deadline path)")
    deadline.add_argument("--expect-version", dest="expect_version", type=int)
    deadline.set_defaults(handler=cmd_deadline)
    next_cmd = lib.add_subcommand(subparsers, "next",
                                  "highest-scored claimable task (advisory)")
    next_cmd.set_defaults(handler=cmd_next)
    version = lib.add_subcommand(subparsers, "version", "print the version")
    version.set_defaults(handler=cmd_version)


def _handler(args, ctx):
    handler = getattr(args, "handler", None)
    if handler is None:
        raise lib.SwarmError(
            "USAGE",
            "a subcommand is required: home|init|doctor|enter|verify-share|"
            "duplicates|agents|status|session-guard|deadline|next|version",
            lib.EXIT_USAGE)
    return handler(args, ctx)


def main(argv=None):
    return lib.run("swarm", __doc__, add_subcommands, _handler, argv)


if __name__ == "__main__":
    sys.exit(main())
