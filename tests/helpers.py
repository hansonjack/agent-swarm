"""Shared helpers for the agent-swarm acceptance suite.

Contract: D:\\agentswarm\\_build\\CONTRACT.md (authoritative).
Rules followed by every test in this directory (CONTRACT §11):
  * stdlib only, Python 3.9+, Windows/macOS/Linux safe;
  * every test owns a ``tempfile.mkdtemp()`` swarm home, never the real user home;
  * assertions look at exit codes and the single-JSON-object envelope, never at human output.

The helper intentionally does not import ``swarmlib`` at module import time: test_unit.py
skips with an explicit "blocked: scripts/swarmlib.py missing" message while the engine is
still being written.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
SKILL_ROOT = TESTS_DIR.parent
SCRIPTS_DIR = SKILL_ROOT / "scripts"
SCHEMAS_DIR = SKILL_ROOT / "schemas"
FIXTURES_DIR = TESTS_DIR / "fixtures"

# CONTRACT §7.1 exit codes.
EXIT_OK = 0
EXIT_USAGE = 2          # usage / schema / semantic / acceptance failure
EXIT_CONFLICT = 3       # version, claim, lease, lock, duplicate conflict
EXIT_NOT_FOUND = 4      # not found / home unavailable
EXIT_POLICY = 5         # policy / budget / approval
EXIT_INTERNAL = 6

# CONTRACT §3 identifier formats.
# CONTRACT §13 A15.1 widening: 6..16 hex suffix; deterministic ids are P-goal-<12hex>.
PROJECT_ID_RE = re.compile(r"^P-[a-z0-9][a-z0-9-]{0,39}-[0-9a-f]{6,16}$")
GOAL_PROJECT_ID_RE = re.compile(r"^P-goal-[0-9a-f]{12}$")
GOAL_KEY_RE = re.compile(r"^[0-9a-f]{16}$")
TASK_ID_RE = re.compile(r"^T-[0-9]{3,}$")
FENCING_RE = re.compile(r"^[0-9]+-[0-9a-f]{8}$")
DELIVERY_ID_RE = re.compile(r"^DL-[0-9]{3,}$")
DECISION_ID_RE = re.compile(r"^D-[0-9]{3,}$")
HANDOFF_ID_RE = re.compile(r"^H-[0-9]{3,}$")
SIGNAL_ID_RE = re.compile(r"^PH-[0-9]{3,}$")
EVENT_ID_RE = re.compile(r"^E-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{4}$")
AGENT_ID_RE = re.compile(r"^A-[a-z0-9][a-z0-9-]{1,59}$")
TS_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


# --------------------------------------------------------------------------------------
# availability guards: turn "engine not written yet" into a loud, explicit skip
# --------------------------------------------------------------------------------------

def script_path(script):
    """Absolute path of scripts/<script>."""
    return SCRIPTS_DIR / script


def require_scripts(*names):
    """Skip with a reproducible 'blocked:' message when a script is missing."""
    missing = [n for n in names if not (SCRIPTS_DIR / n).is_file()]
    if missing:
        raise unittest.SkipTest(
            "blocked: %s missing (engine not finished yet); repro: python -m unittest "
            "discover -s tests -v from %s" % (", ".join("scripts/" + n for n in missing), SKILL_ROOT)
        )


def require_schemas(*names):
    """Skip when a schema file has not been authored yet."""
    missing = [n for n in names if not (SCHEMAS_DIR / (n + ".schema.json")).is_file()]
    if missing:
        raise unittest.SkipTest(
            "blocked: %s missing (schemas not finished yet)" % ", ".join("schemas/%s.schema.json" % n for n in missing)
        )


def require_fixtures(*relpaths):
    missing = [p for p in relpaths if not (FIXTURES_DIR / p).is_file()]
    if missing:
        raise unittest.SkipTest("blocked: %s missing (fixtures not authored yet)" % ", ".join("tests/fixtures/" + p for p in missing))


def cli_help_text(script, *sub_args):
    """Return (returncode, stdout+stderr) of ``python scripts/<script> [sub] --help``."""
    require_scripts(script)
    argv = [sys.executable, str(SCRIPTS_DIR / script)] + [str(arg) for arg in sub_args] + ["--help"]
    try:
        proc = subprocess.run(
            argv, cwd=str(SKILL_ROOT), env=subprocess_env(),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    except subprocess.TimeoutExpired:
        return None, "<timeout>"
    return proc.returncode, (_decode(proc.stdout) + _decode(proc.stderr))


def subcommand_available(script, subcommand):
    """True when ``python scripts/<script> <subcommand> --help`` parses."""
    code, _text = cli_help_text(script, subcommand)
    return code == 0


def subcommand_flag_available(script, subcommand, flag):
    """True when an implemented subcommand documents ``flag`` in its --help."""
    code, text = cli_help_text(script, subcommand)
    return code == 0 and flag in (text or "")


def require_subcommand(script, subcommand):
    """Skip with a clear 'blocked:' message while a documented subcommand is unimplemented."""
    code, text = cli_help_text(script, subcommand)
    if code == 0:
        return
    lowered = (text or "").lower()
    if "invalid choice" in lowered or "unrecognized" in lowered or "no such" in lowered:
        raise unittest.SkipTest(
            "blocked: %s %s not implemented (CONTRACT §13); repro: cd %s && "
            "python scripts/%s %s --help" % (script, subcommand, SKILL_ROOT, script, subcommand))


def require_subcommand_flag(script, subcommand, flag):
    """Skip while a documented flag of an implemented subcommand is missing."""
    code, text = cli_help_text(script, subcommand)
    if code != 0:
        raise unittest.SkipTest(
            "blocked: %s %s not implemented (CONTRACT §13); repro: cd %s && "
            "python scripts/%s %s --help" % (script, subcommand, SKILL_ROOT, script, subcommand))
    if flag not in (text or ""):
        raise unittest.SkipTest(
            "blocked: %s %s %s not implemented (CONTRACT §13); repro: cd %s && "
            "python scripts/%s %s --help" % (script, subcommand, flag, SKILL_ROOT, script, subcommand))


def a17_available():
    """True once the A17 amendment is implemented (sentinel: swarm.py duplicates)."""
    return subcommand_available("swarm.py", "duplicates")


def require_a17(feature):
    """Skip A17 regression tests with a reproducible BLOCKED reason until A17 lands."""
    if not a17_available():
        raise unittest.SkipTest(
            "blocked: A17 %s not implemented yet (CONTRACT §13 A17); repro: cd %s && "
            "python scripts/swarm.py duplicates --help" % (feature, SKILL_ROOT))


def a18_available():
    """True once A18 worker fan-out is implemented (sentinel: enter --role / --task)."""
    return (subcommand_flag_available("discover_project.py", "enter", "--role")
            or subcommand_flag_available("discover_project.py", "enter", "--task"))


def require_a18(feature):
    """Skip A18 worker tests with a reproducible BLOCKED reason until A18 lands."""
    if not a18_available():
        raise unittest.SkipTest(
            "blocked: A18 %s not implemented yet (CONTRACT §13 A18); repro: cd %s && "
            "python scripts/discover_project.py enter --help" % (feature, SKILL_ROOT))


def a18_agents_available():
    """True once `swarm.py agents` exists (A18.2)."""
    return subcommand_available("swarm.py", "agents")


def require_a18_agents(feature):
    if not a18_agents_available():
        raise unittest.SkipTest(
            "blocked: A18 %s not implemented yet (CONTRACT §13 A18.2); repro: cd %s && "
            "python scripts/swarm.py agents --help" % (feature, SKILL_ROOT))


def a18_assignment_available():
    """True once assigned mode exists (`enter --task`)."""
    return subcommand_flag_available("discover_project.py", "enter", "--task")


def require_a18_assignment(feature):
    if not a18_assignment_available():
        raise unittest.SkipTest(
            "blocked: A18 %s not implemented yet (CONTRACT §13 A18.1); repro: cd %s && "
            "python scripts/discover_project.py enter --help" % (feature, SKILL_ROOT))


def require_swarmlib():
    """Import scripts/swarmlib.py.

    Missing file -> SkipTest("blocked: ..."). A present-but-unimportable module raises
    (SyntaxError et al.), which is a genuine engine failure, not a blocker.
    """
    require_scripts("swarmlib.py")
    scripts = str(SCRIPTS_DIR)
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import importlib
    return importlib.import_module("swarmlib")


# --------------------------------------------------------------------------------------
# fixtures / filesystem
# --------------------------------------------------------------------------------------

def fixture_path(relpath):
    return FIXTURES_DIR / relpath


def load_fixture(relpath):
    require_fixtures(relpath)
    with (FIXTURES_DIR / relpath).open("r", encoding="utf-8") as handle:
        return json.load(handle)


def read_json_file(path):
    with Path(path).open("r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json_file(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(obj, indent=2, ensure_ascii=False, sort_keys=False) + "\n"
    path.write_bytes(data.encode("utf-8"))
    return path


def write_text_file(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return path


def sha256_of(path):
    """Return (hexdigest, byte length) of the real file content."""
    digest = hashlib.sha256()
    size = 0
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


# --------------------------------------------------------------------------------------
# time helpers (CONTRACT §3: UTC RFC3339, second precision)
# --------------------------------------------------------------------------------------

def now_utc():
    return datetime.now(timezone.utc).replace(microsecond=0)


def utc_ts(moment=None):
    return (moment or now_utc()).strftime("%Y-%m-%dT%H:%M:%SZ")


def ts_seconds_ago(seconds):
    return utc_ts(now_utc() - timedelta(seconds=seconds))


def ts_days_ago(days):
    return utc_ts(now_utc() - timedelta(days=days))


# --------------------------------------------------------------------------------------
# recursive JSON probes (response ``data`` shapes are not fully pinned by the contract
# except for a few commands; these locate the documented payload without over-fitting)
# --------------------------------------------------------------------------------------

def iter_dicts(obj):
    if isinstance(obj, dict):
        yield obj
        for value in obj.values():
            for item in iter_dicts(value):
                yield item
    elif isinstance(obj, list):
        for value in obj:
            for item in iter_dicts(value):
                yield item


def find_first_key(obj, key):
    for node in iter_dicts(obj):
        if key in node:
            return node[key]
    return None


def find_dict_with_keys(obj, keys):
    wanted = set(keys)
    for node in iter_dicts(obj):
        if wanted.issubset(node.keys()):
            return node
    return None


def find_dict_with_key(obj, key):
    for node in iter_dicts(obj):
        if key in node:
            return node
    return None


def collect_ids(obj, pattern):
    """All string values that match ``pattern`` anywhere in a JSON payload."""
    found = set()
    for node in iter_dicts(obj):
        for value in node.values():
            if isinstance(value, str) and pattern.match(value):
                found.add(value)
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, str) and pattern.match(item):
                        found.add(item)
    return found


def task_id_of(value):
    """Best-effort task id from a candidate row (str, or dict with task_id)."""
    if isinstance(value, str):
        return value if TASK_ID_RE.match(value) else None
    if isinstance(value, dict):
        candidate = value.get("task_id")
        if isinstance(candidate, str) and TASK_ID_RE.match(candidate):
            return candidate
        nested = find_first_key(value, "task_id")
        if isinstance(nested, str) and TASK_ID_RE.match(nested):
            return nested
    return None


def find_task_doc(obj):
    """Locate a full task document inside a response payload."""
    for node in iter_dicts(obj):
        if "task_id" in node and "acceptance_criteria" in node and "status" in node:
            return node
    return None


def find_claim_doc(obj):
    for node in iter_dicts(obj):
        if "fencing_token" in node and "claim_seq" in node:
            return node
    return None


def find_checks_dict(obj):
    """Locate the ``checks`` map of validate_delivery.py."""
    for node in iter_dicts(obj):
        if {"artifacts_exist", "hashes_match", "tests_passed", "acceptance_complete"}.issubset(node.keys()):
            return node
    return None


# --------------------------------------------------------------------------------------
# project state inspection (tests may legitimately read state files; never write them
# except for fixtures under the test's own temp home / project directory)
# --------------------------------------------------------------------------------------

def project_dir(home, project_id):
    return Path(home) / "projects" / str(project_id)


def read_task(home, project_id, task_id):
    return read_json_file(project_dir(home, project_id) / "board" / "tasks" / ("%s.json" % task_id))


def read_live_claim(home, project_id, task_id):
    return read_json_file(project_dir(home, project_id) / "board" / "claims" / ("%s.json" % task_id))


def parse_ts(value):
    """Strict contract-timestamp parse (mirrors swarmlib.parse_ts)."""
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=timezone.utc)


def now_utc_ts():
    return datetime.now(timezone.utc)


def claim_expired(claim, now=None):
    until = claim.get("lease_until")
    if not isinstance(until, str) or not TS_RE.match(until):
        return True
    return parse_ts(until) <= (now or now_utc_ts())


def live_claim_files(home, project_id):
    claims = project_dir(home, project_id) / "board" / "claims"
    if not claims.is_dir():
        return []
    return sorted(p for p in claims.glob("*.json") if p.is_file())


def claim_history_files(home, project_id):
    history = project_dir(home, project_id) / "board" / "claims" / "history"
    if not history.is_dir():
        return []
    return sorted(history.glob("*.json"))


def read_project(home, project_id):
    return read_json_file(project_dir(home, project_id) / "PROJECT.json")


def read_delivery(home, project_id, delivery_id):
    return read_json_file(project_dir(home, project_id) / "delivery" / ("%s.json" % delivery_id))


def read_events(project_dir_path):
    """All persisted events in append order across day shards."""
    events = []
    events_dir = Path(project_dir_path) / "board" / "events"
    if not events_dir.is_dir():
        return events
    for day_file in sorted(events_dir.glob("*.jsonl")):
        for line in day_file.read_text(encoding="utf-8").splitlines():
            if line.strip():
                events.append(json.loads(line))
    return events


def count_events(project_dir_path, event_type=None, agent_id=None):
    total = 0
    for event in read_events(project_dir_path):
        if event_type is not None and event.get("type") != event_type:
            continue
        if agent_id is not None and event.get("agent_id") != agent_id:
            continue
        total += 1
    return total


def events_on_day(project_dir_path, day="%Y-%m-%d"):
    day_file = Path(project_dir_path) / "board" / "events" / (datetime.now(timezone.utc).strftime(day) + ".jsonl")
    if not day_file.is_file():
        return day_file, []
    payload = day_file.read_text(encoding="utf-8")
    events = [json.loads(line) for line in payload.splitlines() if line.strip()]
    return day_file, events


# --------------------------------------------------------------------------------------
# subprocess invocation
# --------------------------------------------------------------------------------------

def _decode(raw):
    if raw is None:
        return ""
    if isinstance(raw, bytes):
        return raw.decode("utf-8", "replace")
    return raw


def subprocess_env(extra=None):
    """Environment for the child: never inherit a real swarm home/agent.

    The whole AGENT_SWARM_* namespace is scrubbed. A test run started from a
    client that the input layer dispatched inherits the entry prompt, launch id,
    goal file, project/workdir and trace id; any of them can make a child CLI
    act on the dispatcher state. Tests opt back in through ``extra``; the two
    defaults below are applied after the scrub.
    """
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("AGENT_SWARM_")
    }
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    # v1.12: legacy acceptance tests predate the election; the new election
    # tests opt in explicitly with AGENT_SWARM_ELECTION=on.
    env["AGENT_SWARM_ELECTION"] = "off"
    # Never let a non-interactive test run fall into the install-time input
    # wizard; test_input exercises setup explicitly.
    env["AGENT_SWARM_NO_INPUT_SETUP"] = "1"
    # Test safety: never let a unit test auto-dispatch a real client process.
    env["AGENT_SWARM_NO_AUTO_DISPATCH"] = "1"
    if extra:
        env.update({str(k): str(v) for k, v in extra.items()})
    return env


class CLIResult:
    """Result of one CLI invocation, including the exact command for repro messages."""

    def __init__(self, argv, returncode, stdout="", stderr="", style="after", timed_out=False,
                 stdout_bytes=None, stderr_bytes=None):
        self.argv = list(argv)
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.style = style
        self.timed_out = timed_out
        # Raw bytes are retained so tests can assert UTF-8 output independently of the
        # console code page (CONTRACT §13 A12).
        self.stdout_bytes = stdout_bytes
        self.stderr_bytes = stderr_bytes

    @property
    def command_line(self):
        return subprocess.list2cmdline([str(part) for part in self.argv])

    def describe(self, note=""):
        chunks = []
        if note:
            chunks.append(note)
        chunks.append("command: %s" % self.command_line)
        chunks.append("exit code: %r%s" % (self.returncode, " (TIMEOUT)" if self.timed_out else ""))
        chunks.append("stdout:\n%s" % (self.stdout if self.stdout else "<empty>"))
        chunks.append("stderr:\n%s" % (self.stderr if self.stderr else "<empty>"))
        return "\n".join(chunks)

    def parse(self):
        """Parse stdout as exactly one JSON object; AssertionError otherwise."""
        text = self.stdout.strip()
        if not text:
            raise AssertionError(self.describe("expected exactly one JSON object on stdout, got nothing"))
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise AssertionError(self.describe("stdout is not a single JSON object (%s)" % exc))
        if not isinstance(payload, dict):
            raise AssertionError(self.describe("stdout JSON must be an object, got %s" % type(payload).__name__))
        return payload


def _looks_like_argument_parse_error(stderr):
    markers = (
        "unrecognized arguments",
        "invalid choice",
        "the following arguments are required",
        "error: argument",
    )
    return any(marker in stderr for marker in markers) and "Traceback" not in stderr


def _build_argv(script, sub_args, common_args, style):
    argv = [sys.executable, str(SCRIPTS_DIR / script)]
    if style == "before":
        argv.extend(common_args)
        argv.extend(sub_args)
    else:
        argv.extend(sub_args)
        argv.extend(common_args)
    return argv


def invoke(script, sub_args, common_args, style="after", env=None, cwd=None, timeout=180):
    """Run one CLI invocation and return a CLIResult.

    Common flags may be documented either before or after the subcommand; scripts differ.
    We try the requested style first and retry the other style only when the first attempt
    failed with an argparse-style usage error and produced no JSON on stdout. Mutating
    commands therefore never execute twice because a real failure always prints its JSON
    envelope (CONTRACT §7.1) before exiting non-zero.
    """
    require_scripts(script)
    orders = []
    for candidate in (style, "before", "after"):
        if candidate not in orders:
            orders.append(candidate)
    last = None
    for candidate in orders:
        argv = _build_argv(script, sub_args, common_args, candidate)
        try:
            proc = subprocess.run(
                argv,
                cwd=str(cwd or SKILL_ROOT),
                env=subprocess_env(env),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            return CLIResult(
                argv,
                None,
                _decode(exc.stdout),
                _decode(exc.stderr) + "\n[TIMEOUT after %ss]" % timeout,
                style=candidate,
                timed_out=True,
                stdout_bytes=exc.stdout if isinstance(exc.stdout, bytes) else None,
                stderr_bytes=exc.stderr if isinstance(exc.stderr, bytes) else None,
            )
        result = CLIResult(argv, proc.returncode, _decode(proc.stdout), _decode(proc.stderr),
                           style=candidate, stdout_bytes=proc.stdout, stderr_bytes=proc.stderr)
        last = result
        if result.returncode == 0 or result.stdout.strip():
            return result
        if not _looks_like_argument_parse_error(result.stderr):
            return result
    return last


def popen_cli(script, sub_args, common_args, style="after", env=None, cwd=None):
    """Start a CLI process without waiting (used by the concurrent-claim test)."""
    require_scripts(script)
    argv = _build_argv(script, sub_args, common_args, style)
    proc = subprocess.Popen(
        argv,
        cwd=str(cwd or SKILL_ROOT),
        env=subprocess_env(env),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return proc, argv


def finish_popen(proc, argv, style="after", timeout=180):
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        stdout, stderr = proc.communicate()
        return CLIResult(argv, None, _decode(stdout), _decode(stderr) + "\n[TIMEOUT after %ss]" % timeout,
                         style=style, timed_out=True, stdout_bytes=stdout, stderr_bytes=stderr)
    return CLIResult(argv, proc.returncode, _decode(stdout), _decode(stderr), style=style,
                     stdout_bytes=stdout, stderr_bytes=stderr)


# --------------------------------------------------------------------------------------
# base TestCase
# --------------------------------------------------------------------------------------

class SwarmTestCase(unittest.TestCase):
    """Owns one temp swarm home per test and provides the subprocess + assertion helpers."""

    AGENT = "A-test-01"
    CLIENT = "other"
    SESSION = "sess-test-1"

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="agent-swarm-test-"))
        self.addCleanup(shutil.rmtree, str(self.home), True)
        self.project = None
        self._flag_style = "after"
        self._draft_seq = 0

    # -- invocation ------------------------------------------------------------------

    def _common_args(self, home, project, agent, client, session, json_mode):
        common = []
        home_path = self.home if home is None else home
        if home_path is not False and home_path is not None:
            common.extend(["--home", str(home_path)])
        project_value = self.project if project is None else project
        if project_value is not False and project_value is not None:
            common.extend(["--project", str(project_value)])
        agent_value = self.AGENT if agent is None else agent
        if agent_value is not False and agent_value is not None:
            common.extend(["--agent", str(agent_value)])
        if client is not None:
            common.extend(["--client", str(client)])
        if session is not None:
            common.extend(["--session", str(session)])
        if json_mode:
            common.append("--json")
        return common

    def cli(self, script, *args, home=None, project=None, agent=None, client=None, session=None,
            json_mode=True, env=None, timeout=180, cwd=None):
        common = self._common_args(home, project, agent, client, session, json_mode)
        sub_args = [str(arg) for arg in args if arg is not None]
        result = invoke(script, sub_args, common, style=self._flag_style, env=env,
                        timeout=timeout, cwd=cwd)
        self._flag_style = result.style
        return result

    def popen(self, script, *args, home=None, project=None, agent=None, client=None, env=None):
        common = self._common_args(home, project, agent, client, None, True)
        sub_args = [str(arg) for arg in args if arg is not None]
        return popen_cli(script, sub_args, common, style=self._flag_style, env=env)

    def finish(self, proc, argv, timeout=180):
        return finish_popen(proc, argv, style=self._flag_style, timeout=timeout)

    # -- envelope assertions (CONTRACT §7.1) -----------------------------------------

    def assert_ok(self, result, expected_script=None, note=""):
        """Assert exit 0 + {"ok": true, "command": ..., "data": {...}}; return the envelope."""
        self.assertEqual(result.returncode, 0, msg=result.describe(note or "expected exit code 0"))
        body = result.parse()
        self.assertIs(body.get("ok"), True, msg=result.describe("envelope ok must be true"))
        command = body.get("command")
        self.assertIsInstance(command, str, msg=result.describe("success envelope needs a string 'command'"))
        self.assertTrue(command, msg=result.describe("success envelope 'command' must not be empty"))
        if expected_script is not None:
            head = command.split(".")[0]
            self.assertIn(head, (expected_script, expected_script + ".py"),
                          msg=result.describe("command must start with %r" % expected_script))
        data = body.get("data")
        self.assertIsInstance(data, dict, msg=result.describe("success envelope needs a 'data' object"))
        return body

    def assert_failure(self, result, code=None, codes=None, exit_code=None, exit_codes=None, note=""):
        """Assert non-zero exit + {"ok": false, "error": {"code", "message", ...}}; return envelope."""
        self.assertNotEqual(result.returncode, 0, msg=result.describe(note or "expected a non-zero exit code"))
        if exit_code is not None:
            self.assertEqual(result.returncode, exit_code, msg=result.describe(note or "unexpected exit code"))
        if exit_codes is not None:
            self.assertIn(result.returncode, tuple(exit_codes),
                          msg=result.describe(note or "unexpected exit code (expected one of %r)" % (tuple(exit_codes),)))
        body = result.parse()
        self.assertIs(body.get("ok"), False, msg=result.describe("failure envelope ok must be false"))
        error = body.get("error")
        self.assertIsInstance(error, dict, msg=result.describe("failure envelope needs an 'error' object"))
        error_code = error.get("code")
        self.assertIsInstance(error_code, str, msg=result.describe("error.code must be a string"))
        self.assertTrue(error_code, msg=result.describe("error.code must not be empty"))
        message = error.get("message")
        self.assertIsInstance(message, str, msg=result.describe("error.message must be a string"))
        self.assertTrue(message, msg=result.describe("error.message must not be empty"))
        if code is not None:
            expected = (code,) if isinstance(code, str) else tuple(code)
            self.assertIn(error_code, expected,
                          msg=result.describe("expected error.code in %r, got %r" % (expected, error_code)))
        if codes is not None:
            self.assertIn(error_code, tuple(codes),
                          msg=result.describe("expected error.code in %r, got %r" % (tuple(codes), error_code)))
        return body

    # -- encoding assertion (CONTRACT §13 A12) --------------------------------------

    def assert_stdout_utf8(self, result, note=""):
        """Assert the raw stdout bytes are valid UTF-8 regardless of console code page."""
        raw = result.stdout_bytes
        self.assertIsNotNone(raw, msg="test harness did not capture raw stdout bytes")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            self.fail(result.describe("%s: --json stdout must be valid UTF-8; raw bytes=%r (%s)"
                                      % (note or "CONTRACT §13 A12", raw[:300], exc)))
        body = result.parse()
        return body, text

    # -- convenience -----------------------------------------------------------------

    def write_json(self, path, obj):
        return write_json_file(path, obj)

    def next_draft_path(self, stem):
        self._draft_seq += 1
        return self.home / "drafts" / ("%s-%02d.json" % (stem, self._draft_seq))
