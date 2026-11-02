"""Regression tests for the remaining core/board review findings.

Derived from the 2026-11-02 review reports (workbuddy P2-2/P2-3 + zcode
§5.1), covering the fixes not already handled by ``test_review_core`` /
``test_review_state``:

* SW-3 - lock stale recovery is liveness-aware (owner.json host/pid/nonce):
  a live same-host holder is never reclaimed, the release/reclaim re-read the
  nonce, and a successor's lock is never deleted or stolen.
* SW-4 - ``next_claim_seq`` no longer swallows a corrupt live claim: the
  fencing ``claim_seq`` is never silently reused; only the benign
  claim-disappeared (NOT_FOUND) race falls back to the history maximum.
* SW-5 - Windows sharing-violation retries use a real, parameterisable budget
  and exhaustion raises ``FILE_BUSY`` (exit 3) instead of a bare
  ``PermissionError`` surfacing as INTERNAL (exit 6).
* SW-6 - event append uses an incremental, mtime+size validated index instead
  of re-parsing every event file under the ``events`` lock; heartbeat dedupe
  and the per-agent rate window keep their exact semantics.
* BD-1 - an orphan ``board/notes/detail/N-*.txt`` (crash between detail write
  and note publish) no longer makes every later detail-bearing note fail after
  32 attempts with a permanent INTERNAL.
* BD-2 - ``board snapshot`` replays the whole window like ``board read`` before
  slicing the unread rows, so cross-cursor PATCH replacement / FAIL
  invalidation produce the same conclusion for the same note.

Run from the skill root::

    python -m unittest discover -s tests -p "test_review_hardening.py" -v
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

try:
    import helpers
except ImportError:  # pragma: no cover - direct execution from tests/
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import helpers

sys.path.insert(0, str(helpers.SCRIPTS_DIR))

try:
    import swarmlib as lib  # noqa: E402
except Exception:  # pragma: no cover - engine missing
    lib = None


def _require_lib(testcase):
    if lib is None:
        testcase.skipTest("blocked: scripts/swarmlib.py missing")


def _event_line(event):
    return json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"


class HardeningCase(unittest.TestCase):
    """One throw-away directory per test; shared swarmlib import."""

    @classmethod
    def setUpClass(cls):
        cls.lib = helpers.require_swarmlib()
        _require_lib(cls)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agent-swarm-hardening-"))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def dead_pid(self):
        """Pid of a process that has certainly exited."""
        proc = subprocess.Popen([sys.executable, "-c", "pass"],
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        proc.wait(timeout=30)
        return proc.pid

    def project_dir(self, name="P-test-abcdef"):
        pdir = self.tmp / "projects" / name
        (pdir / "board" / "events").mkdir(parents=True, exist_ok=True)
        (pdir / "board" / "claims" / "history").mkdir(parents=True, exist_ok=True)
        return pdir


# --------------------------------------------------------------------------------------
# SW-3: lock ownership / liveness / stale recovery
# --------------------------------------------------------------------------------------

class LockOwnershipTests(HardeningCase):
    def lock_dir(self, name="guard"):
        return self.tmp / ".lock" / (name + ".lock")

    def make_owner(self, name, pid, host, nonce="original-nonce", age=900):
        path = self.lock_dir(name)
        path.mkdir(parents=True, exist_ok=True)
        helpers.write_json_file(path / "owner.json", {
            "pid": pid,
            "host": host,
            "nonce": nonce,
            "agent_id": "",
            "acquired_at": helpers.ts_seconds_ago(age),
        })
        ancient = time.time() - age
        os.utime(path, (ancient, ancient))
        return path

    def test_live_same_host_owner_is_never_reclaimed_even_when_mtime_is_old(self):
        path = self.make_owner("live", os.getpid(), socket.gethostname())
        with self.assertRaises(lib.SwarmError) as ctx:
            with lib.lock(self.tmp, "live", timeout=0.3, stale_seconds=0.05):
                self.fail("a lock held by a live local pid must not be acquired")
        self.assertEqual(ctx.exception.code, "LOCK_TIMEOUT")
        self.assertTrue(path.is_dir(), msg="the live holder's lock must be untouched")
        self.assertEqual(helpers.read_json_file(path / "owner.json")["nonce"],
                         "original-nonce")

    def test_dead_same_host_owner_with_old_mtime_is_recovered(self):
        self.make_owner("dead", self.dead_pid(), socket.gethostname())
        with lib.lock(self.tmp, "dead", timeout=5, stale_seconds=0.05):
            pass
        self.assertFalse(self.lock_dir("dead").exists())

    def test_cross_host_owner_is_reclaimed_by_mtime(self):
        self.make_owner("remote", os.getpid(), "some-other-host")
        with lib.lock(self.tmp, "remote", timeout=5, stale_seconds=60):
            pass
        self.assertFalse(self.lock_dir("remote").exists())

    def test_orphan_lock_without_owner_json_is_recovered(self):
        path = self.lock_dir("orphan")
        path.mkdir(parents=True)
        ancient = time.time() - 900
        os.utime(path, (ancient, ancient))
        with lib.lock(self.tmp, "orphan", timeout=5, stale_seconds=60):
            pass
        self.assertFalse(path.exists())

    def test_release_does_not_delete_a_successors_lock(self):
        path = self.lock_dir("handoff")
        with lib.lock(self.tmp, "handoff", timeout=5):
            # Simulate the lock having been reclaimed by a successor: the
            # directory now carries someone else's nonce.
            helpers.write_json_file(path / "owner.json", {
                "pid": os.getpid(),
                "host": socket.gethostname(),
                "nonce": "successor-nonce",
                "agent_id": "",
                "acquired_at": helpers.utc_ts(),
            })
        self.assertTrue(path.is_dir(),
                        msg="release must not delete a lock whose nonce changed")
        self.assertEqual(helpers.read_json_file(path / "owner.json")["nonce"],
                         "successor-nonce")

    def test_reclaim_restores_a_lock_it_raced_with_a_successor(self):
        path = self.make_owner("race", self.dead_pid(), "some-other-host",
                               nonce="original-nonce")

        def fake_owner(owner_path):
            if ".stale." in Path(owner_path).name:
                # Between the staleness check and the rename the directory was
                # re-acquired: it now carries a fresh nonce.
                return {"pid": 1, "host": "some-other-host", "nonce": "successor"}
            return {"pid": self.dead_pid(), "host": "some-other-host",
                    "nonce": "original-nonce"}

        with mock.patch.object(lib, "_read_lock_owner", side_effect=fake_owner):
            with self.assertRaises(lib.SwarmError) as ctx:
                with lib.lock(self.tmp, "race", timeout=0.2, stale_seconds=0.05):
                    self.fail("must not acquire a lock that was re-created")
        self.assertEqual(ctx.exception.code, "LOCK_TIMEOUT")
        self.assertTrue(path.is_dir(),
                        msg="the raced successor's lock must be restored, not deleted")
        leftovers = list((self.tmp / ".lock").glob("race.lock.stale.*"))
        self.assertEqual(leftovers, [],
                         msg="restored lock must not leave a stale copy behind")

    def test_pid_liveness_probe(self):
        self.assertTrue(lib._pid_alive(os.getpid()))
        self.assertFalse(lib._pid_alive(self.dead_pid()))


# --------------------------------------------------------------------------------------
# SW-4: next_claim_seq must not swallow a corrupt live claim
# --------------------------------------------------------------------------------------

class ClaimSeqTests(HardeningCase):
    TASK = "T-001"

    def claim_file(self, pdir):
        return pdir / "board" / "claims" / (self.TASK + ".json")

    def test_corrupt_live_claim_raises_instead_of_reusing_the_seq(self):
        pdir = self.project_dir()
        claim = self.claim_file(pdir)
        claim.parent.mkdir(parents=True, exist_ok=True)
        claim.write_text("{ this is not json", encoding="utf-8")
        with self.assertRaises(lib.SwarmError) as ctx:
            lib.next_claim_seq(pdir, self.TASK)
        self.assertEqual(ctx.exception.code, "SCHEMA_INVALID")
        self.assertEqual(ctx.exception.exit_code, lib.EXIT_USAGE)
        self.assertEqual(ctx.exception.details.get("path"), str(claim))

    def test_non_integer_claim_seq_raises(self):
        pdir = self.project_dir()
        helpers.write_json_file(self.claim_file(pdir),
                                {"task_id": self.TASK, "claim_seq": "oops"})
        with self.assertRaises(lib.SwarmError) as ctx:
            lib.next_claim_seq(pdir, self.TASK)
        self.assertEqual(ctx.exception.code, "SCHEMA_INVALID")
        self.assertEqual(ctx.exception.details.get("claim_seq"), "oops")

    def test_history_and_live_claim_produce_the_next_seq(self):
        pdir = self.project_dir()
        helpers.write_json_file(
            pdir / "board" / "claims" / "history" / (self.TASK + ".3.json"),
            {"task_id": self.TASK, "claim_seq": 3})
        helpers.write_json_file(self.claim_file(pdir),
                                {"task_id": self.TASK, "claim_seq": 7})
        self.assertEqual(lib.next_claim_seq(pdir, self.TASK), 8)

    def test_missing_live_claim_uses_history_maximum(self):
        pdir = self.project_dir()
        helpers.write_json_file(
            pdir / "board" / "claims" / "history" / (self.TASK + ".5.json"),
            {"task_id": self.TASK, "claim_seq": 5})
        self.assertEqual(lib.next_claim_seq(pdir, self.TASK), 6)


# --------------------------------------------------------------------------------------
# SW-5: Windows sharing-violation retry budget / FILE_BUSY
# --------------------------------------------------------------------------------------

class FileRetryTests(HardeningCase):
    def test_transient_read_is_retried_and_then_succeeds(self):
        path = self.tmp / "value.json"
        path.write_text('{"ok": true}', encoding="utf-8")
        real_read_text = Path.read_text
        calls = {"n": 0}

        def flaky(self, *args, **kwargs):
            calls["n"] += 1
            if calls["n"] < 3:
                raise PermissionError(13, "sharing violation")
            return real_read_text(self, *args, **kwargs)

        with mock.patch.object(Path, "read_text", flaky):
            text = lib._read_text_with_retry(path, retry_seconds=5)
        self.assertEqual(text, '{"ok": true}')
        self.assertEqual(calls["n"], 3)

    def test_exhausted_read_budget_raises_file_busy(self):
        path = self.tmp / "locked.json"

        def always_locked(self, *args, **kwargs):
            raise PermissionError(13, "sharing violation")

        with mock.patch.object(Path, "read_text", always_locked):
            with self.assertRaises(lib.SwarmError) as ctx:
                lib._read_text_with_retry(path, retry_seconds=0.05)
        self.assertEqual(ctx.exception.code, "FILE_BUSY",
                         msg="exhausted retry budget must be an explicit FILE_BUSY")
        self.assertEqual(ctx.exception.exit_code, lib.EXIT_CONFLICT)
        self.assertEqual(ctx.exception.details.get("path"), str(path))
        self.assertGreater(ctx.exception.details.get("retry_seconds"), 0)

    def test_read_json_propagates_file_busy(self):
        path = self.tmp / "data.json"

        def always_locked(self, *args, **kwargs):
            raise PermissionError(13, "sharing violation")

        with mock.patch.object(Path, "read_text", always_locked):
            with self.assertRaises(lib.SwarmError) as ctx:
                lib.read_json(path)
        self.assertEqual(ctx.exception.code, "FILE_BUSY")

    def test_exhausted_replace_budget_raises_file_busy_and_cleans_tmp(self):
        target = self.tmp / "written.json"
        locked = PermissionError(13, "sharing violation")
        with mock.patch.dict(os.environ,
                             {"AGENT_SWARM_FILE_RETRY_SECONDS": "0.05"}):
            with mock.patch.object(lib.os, "replace", side_effect=locked):
                with self.assertRaises(lib.SwarmError) as ctx:
                    lib.write_json(target, {"version": 1})
        self.assertEqual(ctx.exception.code, "FILE_BUSY")
        self.assertEqual(ctx.exception.exit_code, lib.EXIT_CONFLICT)
        self.assertFalse(target.exists())
        leftovers = [p.name for p in self.tmp.iterdir() if ".tmp" in p.name]
        self.assertEqual(leftovers, [], msg="the temp file must be removed")


# --------------------------------------------------------------------------------------
# SW-6: incremental event index (heartbeat dedupe + rate limit)
# --------------------------------------------------------------------------------------

class EventIndexTests(HardeningCase):
    PROJECT = "P-test-abcdef"
    AGENT = "A-test-01"
    CONFIG = {"version": 1, "defaults": {"max_events_per_minute": 3}}

    def pdir(self):
        pdir = self.project_dir()
        (pdir / "board" / "events").mkdir(parents=True, exist_ok=True)
        return pdir

    def emit(self, pdir, event_type, summary, agent=None, config=None, ts=None):
        if ts is None:
            return lib.emit_event(
                pdir, self.PROJECT, agent or self.AGENT, "other", "sess-h",
                event_type, summary, config=config, details={}, evidence=[])
        return lib.append_event(pdir, {
            "event_id": lib.event_id(ts),
            "project_id": self.PROJECT,
            "ts": ts,
            "agent_id": agent or self.AGENT,
            "client": "other",
            "session_id": "sess-h",
            "type": event_type,
            "summary": summary,
        }, config=config)

    def event_lines(self, pdir):
        lines = []
        for path in sorted((pdir / "board" / "events").glob("*.jsonl")):
            lines.extend(line for line in path.read_text(encoding="utf-8").splitlines()
                         if line.strip())
        return lines

    def test_heartbeat_is_deduped_within_60s(self):
        pdir = self.pdir()
        self.assertIsNotNone(self.emit(pdir, "agent.heartbeat", "first"))
        self.assertIsNone(self.emit(pdir, "agent.heartbeat", "second"))
        self.assertEqual(len(self.event_lines(pdir)), 1,
                         msg="a duplicate heartbeat must not be appended")

    def test_rate_limit_still_exempts_budgeted_types(self):
        pdir = self.pdir()
        config = {"version": 1, "defaults": {"max_events_per_minute": 2}}
        self.emit(pdir, "task.progress", "p1", config=config)
        self.emit(pdir, "task.progress", "p2", config=config)
        with self.assertRaises(lib.SwarmError) as ctx:
            self.emit(pdir, "task.progress", "p3", config=config)
        self.assertEqual(ctx.exception.code, "BUDGET_EXCEEDED")
        # Exempt events are still recorded and do not consume the budget.
        self.assertIsNotNone(self.emit(pdir, "task.completed", "done", config=config))
        with self.assertRaises(lib.SwarmError):
            self.emit(pdir, "task.progress", "p4", config=config)

    def test_warm_path_does_not_rescan_or_reparse_event_files(self):
        pdir = self.pdir()
        config = {"version": 1, "defaults": {"max_events_per_minute": 10000}}
        for index in range(40):
            self.emit(pdir, "task.progress", "warm %d" % index, config=config)
        parsed = {"events": 0}
        real_parse = lib._parse_event_lines

        def counting_parse(chunk):
            events = real_parse(chunk)
            parsed["events"] += len(events)
            return events

        def no_full_scan(events_dir, states):  # pragma: no cover - must not run
            raise AssertionError("warm append must not perform a full event scan")

        with mock.patch.object(lib, "_parse_event_lines", counting_parse), \
                mock.patch.object(lib, "_event_scan_full", no_full_scan):
            for index in range(10):
                self.emit(pdir, "task.progress", "more %d" % index,
                          config=config)
        self.assertEqual(parsed["events"], 0,
                         msg="warm appends must not re-parse the event history")
        self.assertEqual(len(self.event_lines(pdir)), 50)

    def test_external_append_invalidates_the_index(self):
        pdir = self.pdir()
        self.emit(pdir, "agent.joined", "joined")
        self.assertEqual(lib.last_event_for_agent(pdir, self.AGENT)["type"],
                         "agent.joined")
        external = {
            "event_id": lib.event_id(),
            "project_id": self.PROJECT,
            "ts": lib.ts_str(),
            "agent_id": self.AGENT,
            "client": "other",
            "session_id": "",
            "type": "agent.left",
            "summary": "external writer",
        }
        path = lib.events_day_path(pdir, external["ts"])
        with open(str(path), "a", encoding="utf-8", newline="\n") as handle:
            handle.write(_event_line(external))
        last = lib.last_event_for_agent(pdir, self.AGENT)
        self.assertEqual(last["summary"], "external writer",
                         msg="a foreign append must invalidate the cached tail")

    def event_path(self, pdir):
        paths = sorted((pdir / "board" / "events").glob("*.jsonl"))
        self.assertTrue(paths, msg="expected at least one event file")
        return paths[-1]

    def test_truncated_event_file_triggers_a_rebuild(self):
        pdir = self.pdir()
        for index in range(3):
            self.emit(pdir, "task.progress", "before %d" % index)
        self.assertEqual(
            lib.count_agent_events_since(pdir, self.AGENT, 3600), 3)
        self.event_path(pdir).write_text("", encoding="utf-8")
        self.assertIsNone(lib.last_event_for_agent(pdir, self.AGENT),
                          msg="truncation must invalidate the cached index")
        self.assertEqual(lib.count_agent_events_since(pdir, self.AGENT, 3600), 0)

    def test_malformed_lines_are_skipped_like_before(self):
        pdir = self.pdir()
        path = pdir / "board" / "events" / (lib.day_of(lib.ts_str()) + ".jsonl")
        good = {
            "event_id": lib.event_id(),
            "project_id": self.PROJECT,
            "ts": lib.ts_str(),
            "agent_id": self.AGENT,
            "client": "other",
            "session_id": "",
            "type": "task.progress",
            "summary": "good",
        }
        path.write_text(_event_line(good) + "{broken json\n" + _event_line(good),
                        encoding="utf-8")
        self.assertEqual(
            lib.count_agent_events_since(pdir, self.AGENT, 3600), 2)
        self.assertEqual(lib.last_event_for_agent(pdir, self.AGENT)["summary"],
                         "good")

    def test_same_size_rewrite_is_detected_by_mtime(self):
        pdir = self.pdir()
        self.emit(pdir, "task.progress", "alpha")
        path = self.event_path(pdir)
        original = path.read_text(encoding="utf-8")
        rewritten = original.replace('"alpha"', '"bravo"')
        self.assertEqual(len(rewritten), len(original))
        path.write_text(rewritten, encoding="utf-8", newline="\n")
        # Some Windows volumes keep the timestamp of two writes in the same tick;
        # force a distinct mtime so this tests the mtime guard, not the clock.
        stat = path.stat()
        os.utime(str(path), ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
        last = lib.last_event_for_agent(pdir, self.AGENT)
        self.assertEqual(last["summary"], "bravo",
                         msg="a same-size rewrite must be caught by the mtime guard")

    def test_rewrite_with_different_newlines_is_detected_by_the_tail_hash(self):
        pdir = self.pdir()
        self.emit(pdir, "task.progress", "alpha")
        path = self.event_path(pdir)
        raw = path.read_bytes()
        rewritten = raw.replace(b'"alpha"', b'"bravo"').replace(b"\n", b"\r\n")
        self.assertGreater(len(rewritten), len(raw),
                           msg="test fixture must look like an append by size")
        path.write_bytes(rewritten)
        stat = path.stat()
        os.utime(str(path), ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
        last = lib.last_event_for_agent(pdir, self.AGENT)
        self.assertEqual(last["summary"], "bravo",
                         msg="a rewrite that only *grows* the file must not be "
                             "mistaken for an append; the cached tail hash catches it")


# --------------------------------------------------------------------------------------
# Board CLI helpers (BD-1 / BD-2)
# --------------------------------------------------------------------------------------

class BoardHardeningCase(helpers.SwarmTestCase):
    PROJECT_NAME = "Hardening Board Project"
    GOAL = "Exercise board review hardening end to end."
    ALL_CAPS = "research,implementation,testing,verification"

    def setUp(self):
        super().setUp()
        self.assert_ok(self.cli("init_swarm.py", "init", project=False),
                       "init_swarm")
        body = self.assert_ok(self.cli(
            "discover_project.py", "create", "--name", self.PROJECT_NAME,
            "--goal-statement", self.GOAL, project=False), "discover_project")
        project_id = helpers.find_first_key(body, "project_id")
        self.assertIsNotNone(project_id, msg="create returned no project_id")
        self.project = project_id

    def project_dir(self):
        return helpers.project_dir(self.home, self.project)

    def join_agent(self):
        return self.assert_ok(self.cli(
            "discover_project.py", "join", "--capabilities", self.ALL_CAPS,
            agent=self.AGENT), "discover_project")

    def board(self, *args, agent=None):
        return self.cli("board.py", *args, agent=agent)

    def note(self, kind, content, *, delegation=None, detail_text=None):
        args = ["note", "--type", kind, "--content", content]
        if delegation is not None:
            args += ["--delegation-id", delegation]
        if detail_text is not None:
            args += ["--detail-text", detail_text]
        result = self.board(*args)
        body = self.assert_ok(result, "board")
        self.assertEqual(body.get("command"), "board.note",
                         msg=result.describe("wrong command name"))
        return body["data"]

    def read(self):
        result = self.board("read", agent=False)
        body = self.assert_ok(result, "board")
        self.assertEqual(body.get("command"), "board.read")
        return body["data"]

    def snapshot(self):
        result = self.board("snapshot")
        body = self.assert_ok(result, "board")
        self.assertEqual(body.get("command"), "board.snapshot")
        return body["data"]


# --------------------------------------------------------------------------------------
# BD-1: orphan detail files must not wedge note allocation
# --------------------------------------------------------------------------------------

class OrphanDetailTests(BoardHardeningCase):
    def test_orphan_detail_file_is_recovered(self):
        self.join_agent()
        detail_dir = self.project_dir() / "board" / "notes" / "detail"
        detail_dir.mkdir(parents=True, exist_ok=True)
        orphan = detail_dir / "N-000001.txt"
        orphan.write_text("detail from a crashed writer\n", encoding="utf-8")

        first = self.note("FACT", "note after the orphan", detail_text="fresh detail")
        self.assertEqual(first["note_id"], "N-000001",
                         msg="the orphan id must be reused, not exhausted")
        self.assertEqual(first["detail"]["bytes"], len("fresh detail".encode("utf-8")))
        self.assertEqual(orphan.read_text(encoding="utf-8"), "fresh detail",
                         msg="the orphan bytes must be replaced by the new note")
        self.assertTrue(
            (self.project_dir() / "board" / "notes" / "N-000001.json").is_file())

        second = self.note("FACT", "second note", detail_text="second detail")
        self.assertEqual(second["note_id"], "N-000002",
                         msg="the board stays writable after the recovery")

    def test_multiple_orphan_details_are_recovered(self):
        self.join_agent()
        detail_dir = self.project_dir() / "board" / "notes" / "detail"
        detail_dir.mkdir(parents=True, exist_ok=True)
        for number in (1, 2, 3):
            (detail_dir / ("N-%06d.txt" % number)).write_text(
                "orphan %d\n" % number, encoding="utf-8")
        note = self.note("FACT", "after three orphans", detail_text="real detail")
        self.assertEqual(note["note_id"], "N-000001")
        self.assertEqual(note["detail"]["bytes"], len("real detail".encode("utf-8")))


# --------------------------------------------------------------------------------------
# BD-2: snapshot and read must agree on a note across the cursor
# --------------------------------------------------------------------------------------

class SnapshotReplayConsistencyTests(BoardHardeningCase):
    FIELDS = ("replaced_ids", "first_ts", "verified", "local_failures",
              "invalidated_by_fail", "invalidated_reason")

    def assert_same_note(self, snapshot_entry, read_entry):
        for field in self.FIELDS:
            self.assertEqual(
                snapshot_entry.get(field), read_entry.get(field),
                msg="snapshot and read disagree on %r for %s"
                    % (field, snapshot_entry.get("note_id")))

    def test_snapshot_applies_cross_cursor_patch_replacement(self):
        self.join_agent()
        first = self.note("PATCH_SUMMARY",
                          "files=a.py | idea=first | evidence=12 passed",
                          delegation="T-101")
        snap1 = self.snapshot()
        self.assertEqual(snap1["cursor_after"], 1)

        second = self.note("PATCH_SUMMARY",
                           "files=a.py | idea=second | evidence=12 passed",
                           delegation="T-101")
        snap2 = self.snapshot()
        self.assertEqual(snap2["cursor_after"], 2)
        self.assertEqual([entry["note_id"] for entry in snap2["unread"]],
                         [second["note_id"]])
        read2 = self.read()
        read_second = [entry for entry in read2["entries"]
                       if entry["note_id"] == second["note_id"]][0]
        self.assert_same_note(snap2["unread"][0], read_second)
        self.assertEqual(snap2["unread"][0]["replaced_ids"], [first["note_id"]],
                         msg="BD-2: a replacement across the cursor must keep its "
                             "replaced_ids")

        self.note("FAIL", "idea=second breaks on empty input", delegation="T-101")
        third = self.note("PATCH_SUMMARY",
                          "files=a.py | idea=third | evidence=12 passed",
                          delegation="T-101")
        snap3 = self.snapshot()
        self.assertEqual(snap3["cursor_after"], 4)
        unread_ids = [entry["note_id"] for entry in snap3["unread"]]
        self.assertIn(third["note_id"], unread_ids,
                      msg="only unread rows are rendered by snapshot")
        snap_third = [entry for entry in snap3["unread"]
                      if entry["note_id"] == third["note_id"]][0]
        read3 = self.read()
        read_third = [entry for entry in read3["entries"]
                      if entry["note_id"] == third["note_id"]][0]
        self.assert_same_note(snap_third, read_third)
        self.assertEqual(snap_third["replaced_ids"],
                         [first["note_id"], second["note_id"]])
        self.assertEqual(snap_third["local_failures"], 1)
        self.assertTrue(snap_third["verified"])

    def test_snapshot_peek_matches_read(self):
        self.join_agent()
        first = self.note("PATCH_SUMMARY",
                          "files=a.py | idea=peek-first | evidence=12 passed",
                          delegation="T-202")
        second = self.note("PATCH_SUMMARY",
                           "files=a.py | idea=peek-second | evidence=12 passed",
                           delegation="T-202")
        result = self.board("snapshot", "--peek")
        snap = self.assert_ok(result, "board")["data"]
        self.assertFalse(
            (self.project_dir() / "board" / "cursors" / ("%s.json" % self.AGENT))
            .exists(), msg="--peek must not persist the cursor")
        read_data = self.read()
        read_patch = [entry for entry in read_data["entries"]
                      if entry["type"] == "PATCH_SUMMARY"][0]
        snap_patch = [entry for entry in snap["unread"]
                      if entry["type"] == "PATCH_SUMMARY"][0]
        self.assert_same_note(snap_patch, read_patch)
        self.assertEqual(snap_patch["replaced_ids"], [first["note_id"]])
        self.assertEqual(snap_patch["note_id"], second["note_id"])


if __name__ == "__main__":  # pragma: no cover
    unittest.main(verbosity=2)
