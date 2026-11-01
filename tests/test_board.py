"""CLI-level acceptance tests for the shared context board (scripts/board.py).

Covers the v1.1 shared-context task (task-4) hard requirements, one temp swarm home
per test:

  1. note -> read -> snapshot: get-time advance, second snapshot empty, --peek,
     read never advances the cursor;
  2. content cap boundaries 99/100/101 and 299/300/301 + truncate-then-validate;
  3. PATCH_SUMMARY evidence gate: 12 placeholder phrases, missing fields, empty
     evidence, "pendingness" quirk, nothing persisted on rejection;
  4. PATCH replacement (same agent + delegation, first-seen ts kept), FAIL
     invalidation of the latest patch, local_failures inheritance, grep over old
     versions;
  5. CLAIM TTL: expired claims filtered by read, kept by read --all;
  6. unread cursor: per-agent lock (concurrent snapshots deliver once), --peek,
     expired claims still advance the cursor, corrupt cursor degrades instead of
     pretending "no unread";
  7. grep: boolean precedence `&` over `|`, parentheses, literal spaces, %/_ as
     literals, --types, total/returned/truncated, limit clamping, term cap, --since;
  8. 2000-entry replay window vs full-history grep (2001 real note files);
  9. unfold: detail files, unknown labels, 100-label cap -> dropped_over_cap,
     unfold never mutates the board;
 10. identity: unregistered agent rejected (exit 4) for note/snapshot/ack, read
     works anonymously;
 11. unknown/missing note fields tolerated, corrupt note files skipped and counted;
 12. schemas/note.schema.json accepts the written document and rejects bad variants.

Run from the skill root: ``python -m unittest discover -s tests -v``.
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

try:
    import helpers
except ImportError:  # pragma: no cover - direct `python tests/test_board.py`
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import helpers


class BoardCLITestCase(helpers.SwarmTestCase):
    """Temp home + project fixture and thin board.py CLI helpers."""

    PROJECT_NAME = "Board Test Project"
    GOAL = "Exercise the shared context board CLI end to end."
    ALL_CAPS = "research,implementation,testing,verification"

    def setUp(self):
        super().setUp()
        self.init_home()
        self.project = self.create_project()

    # -- fixtures -------------------------------------------------------------------

    def init_home(self):
        result = self.cli("init_swarm.py", "init", project=False)
        return self.assert_ok(result, "init_swarm")

    def create_project(self):
        result = self.cli(
            "discover_project.py", "create", "--name", self.PROJECT_NAME,
            "--goal-statement", self.GOAL, project=False)
        body = self.assert_ok(result, "discover_project")
        project_id = helpers.find_first_key(body, "project_id")
        self.assertIsNotNone(
            project_id, msg=result.describe("create response has no project_id"))
        return project_id

    def join_agent(self, agent=None, client="other"):
        result = self.cli(
            "discover_project.py", "join", "--capabilities", self.ALL_CAPS,
            agent=agent or self.AGENT, client=client)
        return self.assert_ok(result, "discover_project")

    def project_dir(self):
        self.assertIsNotNone(self.project, msg="test bug: no project yet")
        return helpers.project_dir(self.home, self.project)

    def notes_dir(self):
        return self.project_dir() / "board" / "notes"

    def cursor_path(self, agent=None):
        return (self.project_dir() / "board" / "cursors"
                / ("%s.json" % (agent or self.AGENT)))

    def note_files(self):
        directory = self.notes_dir()
        if not directory.is_dir():
            return []
        return sorted(directory.glob("N-*.json"))

    def note_docs(self):
        return [helpers.read_json_file(path) for path in self.note_files()]

    def write_raw_note(self, number, doc):
        directory = self.notes_dir()
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / ("N-%06d.json" % number)
        helpers.write_json_file(path, doc)
        return path

    # -- board.py invocations -------------------------------------------------------

    def board(self, *args, agent=None, project=None, json_mode=True):
        return self.cli("board.py", *args, agent=agent, project=project,
                        json_mode=json_mode)

    def note(self, kind, content, *, agent=None, delegation=None, ttl=None,
             detail_text=None, detail_file=None):
        args = ["note", "--type", kind, "--content", content]
        if delegation is not None:
            args += ["--delegation-id", delegation]
        if ttl is not None:
            args += ["--ttl", str(ttl)]
        if detail_file is not None:
            args += ["--detail-file", str(detail_file)]
        if detail_text is not None:
            args += ["--detail-text", detail_text]
        result = self.board(*args, agent=agent)
        body = self.assert_ok(result, "board")
        self.assertEqual(body.get("command"), "board.note",
                         msg=result.describe("wrong command name"))
        return body["data"]

    def expect_note_failure(self, kind, content, *, agent=None, delegation=None,
                            ttl=None, code=None, exit_code=2, note=""):
        args = ["note", "--type", kind, "--content", content]
        if delegation is not None:
            args += ["--delegation-id", delegation]
        if ttl is not None:
            args += ["--ttl", str(ttl)]
        result = self.board(*args, agent=agent)
        return self.assert_failure(result, code=code, exit_code=exit_code, note=note)

    def read(self, all_view=False):
        args = ["read"] + (["--all"] if all_view else [])
        result = self.board(*args, agent=False)
        body = self.assert_ok(result, "board")
        self.assertEqual(body.get("command"), "board.read")
        return body["data"], result

    def snapshot(self, peek=False, agent=None):
        args = ["snapshot"] + (["--peek"] if peek else [])
        result = self.board(*args, agent=agent)
        body = self.assert_ok(result, "board")
        self.assertEqual(body.get("command"), "board.snapshot")
        return body["data"], result

    def ack(self, cursor, agent=None):
        result = self.board("ack", "--cursor", str(cursor), agent=agent)
        body = self.assert_ok(result, "board")
        self.assertEqual(body.get("command"), "board.ack")
        return body["data"], result

    def grep(self, words=None, types=None, limit=None, since=None, agent=False):
        args = ["grep"]
        if words is not None:
            args += ["--words", words]
        if types is not None:
            args += ["--types", types]
        if limit is not None:
            args += ["--limit", str(limit)]
        if since is not None:
            args += ["--since", since]
        result = self.board(*args, agent=agent)
        body = self.assert_ok(result, "board")
        self.assertEqual(body.get("command"), "board.grep")
        return body["data"], result

    def unfold(self, labels, agent=False):
        result = self.board("unfold", "--labels", labels, agent=agent)
        body = self.assert_ok(result, "board")
        self.assertEqual(body.get("command"), "board.unfold")
        return body["data"], result


# ======================================================================================
# 1/6. note -> read -> snapshot: get-time advance, --peek, read does not advance
# ======================================================================================

class NoteReadSnapshotTests(BoardCLITestCase):
    def test_note_read_snapshot_cursor_and_peek(self):
        self.join_agent()
        note = self.note("FACT", "the board keeps stdlib only")
        self.assertEqual(note["status"], "admitted")
        self.assertRegex(note["note_id"], r"^N-[0-9]{3,}$")
        self.assertFalse(note["truncated"])
        self.assertIsNone(note["detail"])
        self.assertRegex(note["dedup_key"], r"^[0-9a-f]{64}$")
        self.assertEqual(note["content"], "the board keeps stdlib only")

        files = self.note_files()
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].name, note["note_id"] + ".json")
        doc = helpers.read_json_file(files[0])
        self.assertEqual(doc["schema_version"], 1)
        self.assertEqual(doc["type"], "FACT")
        self.assertEqual(doc["note_id"], note["note_id"])
        self.assertEqual(helpers.require_swarmlib().validate_doc("note", doc), [],
                         msg="the file board.py wrote must satisfy schemas/note.schema.json")

        read_data, _ = self.read()
        self.assertIn("the board keeps stdlib only", read_data["rendered"])
        self.assertFalse(self.cursor_path().exists(),
                         msg="read must NOT advance / create the unread cursor")

        snap1, _ = self.snapshot()
        self.assertIn("the board keeps stdlib only", snap1["rendered"])
        self.assertEqual([row["note_id"] for row in snap1["unread"]],
                         [note["note_id"]])
        self.assertEqual(snap1["cursor_before"], 0)
        self.assertEqual(snap1["cursor_after"], 1)
        self.assertTrue(snap1["advanced"])
        cursor_doc = helpers.read_json_file(self.cursor_path())
        self.assertEqual(cursor_doc["cursor"], 1)
        self.assertEqual(cursor_doc["agent_id"], self.AGENT)
        self.assertEqual(cursor_doc["project_id"], self.project)

        snap2, _ = self.snapshot()
        self.assertEqual(snap2["unread"], [])
        self.assertEqual(snap2["cursor_before"], 1)
        self.assertEqual(snap2["cursor_after"], 1)
        self.assertFalse(snap2["advanced"])

        second = self.note("FACT", "a second fact")
        peek_data, _ = self.snapshot(peek=True)
        self.assertIn("a second fact", peek_data["rendered"])
        self.assertEqual(peek_data["cursor_before"], 1)
        self.assertEqual(peek_data["cursor_after"], 1)
        self.assertFalse(peek_data["advanced"])
        self.assertTrue(peek_data["peek"])
        self.assertEqual(helpers.read_json_file(self.cursor_path())["cursor"], 1,
                         msg="--peek must not persist the cursor")

        snap3, _ = self.snapshot()
        self.assertEqual([row["note_id"] for row in snap3["unread"]],
                         [second["note_id"]])
        self.assertEqual(snap3["cursor_after"], 2)

        all_data, _ = self.read(all_view=True)
        self.assertTrue(all_data["all"])
        self.assertEqual(len(all_data["entries"]), 2)
        self.assertIn("_label", all_data["entries"][0],
                      msg="read --all keeps the raw audit fields")

    def test_concurrent_snapshots_deliver_unread_once(self):
        self.join_agent()
        self.note("FACT", "delivered exactly once")
        proc1, argv1 = self.popen("board.py", "snapshot", agent=self.AGENT)
        proc2, argv2 = self.popen("board.py", "snapshot", agent=self.AGENT)
        result1 = self.finish(proc1, argv1)
        result2 = self.finish(proc2, argv2)
        body1 = self.assert_ok(result1, "board")
        body2 = self.assert_ok(result2, "board")
        unread1 = body1["data"]["unread"]
        unread2 = body2["data"]["unread"]
        self.assertEqual(len(unread1) + len(unread2), 1,
                         msg=("per-agent cursor lock must deliver the unread note "
                              "exactly once; got %r and %r"
                              % (unread1, unread2)))
        self.assertEqual(helpers.read_json_file(self.cursor_path())["cursor"], 1)

    def test_snapshot_requires_registered_agent(self):
        result = self.board("snapshot", agent=False)
        self.assert_failure(result, code="USAGE", exit_code=2)


# ======================================================================================
# 2/3. content caps + PATCH_SUMMARY evidence gate
# ======================================================================================

class ContentAndEvidenceGateTests(BoardCLITestCase):
    def test_content_cap_boundaries(self):
        self.join_agent()
        for size in (99, 100, 101):
            with self.subTest(type="FACT", size=size):
                data = self.note("FACT", "a" * size)
                self.assertEqual(data["original_length"], size)
                self.assertEqual(data["truncated"], size > 100)
                self.assertEqual(data["content"], "a" * min(size, 100))
                doc = self.note_docs()[-1]
                self.assertEqual(doc["original_length"], size)
                self.assertEqual(doc["truncated"], size > 100)
                self.assertEqual(len(doc["content"]), min(size, 100))

        base = "files=scripts/board.py | idea=x | evidence=passed"
        for size in (299, 300, 301):
            with self.subTest(type="PATCH_SUMMARY", size=size):
                content = base + "z" * (size - len(base))
                self.assertEqual(len(content), size)
                data = self.note("PATCH_SUMMARY", content, delegation="cap-%d" % size)
                self.assertEqual(data["original_length"], size)
                self.assertEqual(data["truncated"], size > 300)
                self.assertEqual(len(data["content"]), min(size, 300))
                doc = self.note_docs()[-1]
                self.assertEqual(doc["original_length"], size)
                self.assertEqual(doc["truncated"], size > 300)
                self.assertEqual(len(doc["content"]), min(size, 300))

    def test_truncation_happens_before_evidence_validation(self):
        self.join_agent()
        content = "files=a.py | idea=" + ("x" * 300) + " | evidence=passed"
        self.assertGreater(len(content), 300)
        before = len(self.note_files())
        body = self.expect_note_failure(
            "PATCH_SUMMARY", content, code="EVIDENCE_PLACEHOLDER",
            note="evidence after char 300 is truncated away -> must be rejected")
        self.assertEqual(body["error"]["details"]["field"], "evidence")
        self.assertEqual(len(self.note_files()), before,
                         msg="rejected PATCH_SUMMARY must not be persisted")

    def test_placeholder_evidence_phrases_rejected_without_file(self):
        self.join_agent()
        phrases = ("tbd", "pending", "not verified", "unverified", "should work",
                   "should pass", "looks right", "looks correct", "seems to work",
                   "to be verified", "will verify", "n/a")
        for phrase in phrases:
            with self.subTest(phrase=phrase):
                content = "files=a.py | idea=b | evidence=%s" % phrase
                body = self.expect_note_failure(
                    "PATCH_SUMMARY", content, code="EVIDENCE_PLACEHOLDER",
                    note="placeholder evidence %r must be rejected" % phrase)
                self.assertEqual(body["error"]["details"].get("field"), "evidence")
        for content in ("idea=b | evidence=passed",
                        "files=a.py | evidence=passed",
                        "files=a.py | idea=b",
                        "files=a.py | idea=b | evidence="):
            with self.subTest(content=content):
                self.expect_note_failure(
                    "PATCH_SUMMARY", content, code="EVIDENCE_PLACEHOLDER",
                    note="missing/empty files/idea/evidence must be rejected")
        self.assertEqual(self.note_files(), [],
                         msg="no rejected PATCH_SUMMARY may be persisted")

    def test_pendingness_passes_gate_but_is_not_a_verified_checkpoint(self):
        self.join_agent()
        data = self.note(
            "PATCH_SUMMARY", "files=a.py | idea=b | evidence=pendingness observed",
            delegation="quirk")
        self.assertEqual(data["status"], "admitted")
        self.assertFalse(data["verified_checkpoint"])
        read_data, _ = self.read()
        self.assertNotIn("[status=verified", read_data["rendered"])
        self.assertNotIn("[status=", read_data["rendered"],
                         msg="no status suffix at all when nothing is verified")

    def test_non_patch_types_are_not_evidence_checked(self):
        self.join_agent()
        data = self.note("FACT", "evidence=pending is plain text for FACT")
        self.assertEqual(data["status"], "admitted")
        data = self.note("FAIL", "evidence=n/a because the test failed")
        self.assertEqual(data["status"], "admitted")

    def test_type_case_normalized_and_delegation_length(self):
        self.join_agent()
        data = self.note("fact", "lowercase type")
        self.assertEqual(data["type"], "FACT")
        data = self.note("Patch_Summary",
                         "files=a.py | idea=b | evidence=12 passed")
        self.assertEqual(data["type"], "PATCH_SUMMARY")
        result = self.board("note", "--type", "FACT", "--content", "x",
                            "--delegation-id", "d" * 129, agent=self.AGENT)
        self.assert_failure(result, code="SCHEMA_INVALID", exit_code=2)

    def test_ignored_none_tokens_write_nothing(self):
        self.join_agent()
        for token in ("(none)", "none", "-", "\u2014"):
            with self.subTest(token=token):
                data = self.note("FACT", token)
                self.assertEqual(data["status"], "ignored")
                self.assertIsNone(data["note_id"])
        self.assertEqual(self.note_files(), [])
        result = self.board("note", "--type", "FACT", "--content", "   ",
                            agent=self.AGENT)
        self.assert_failure(result, code="SCHEMA_INVALID", exit_code=2,
                            note="empty content must be rejected")
        result = self.board("note", "--type", "NOPE", "--content", "x",
                            agent=self.AGENT)
        self.assert_failure(result, code="SCHEMA_INVALID", exit_code=2)


# ======================================================================================
# 4. PATCH replacement + FAIL invalidation + local_failures inheritance
# ======================================================================================

class PatchLifecycleTests(BoardCLITestCase):
    def test_patch_replacement_fail_invalidation_and_inheritance(self):
        self.join_agent()
        first = self.note(
            "PATCH_SUMMARY",
            "files=a.py | idea=first | evidence=parser tests passed",
            delegation="T-101")
        read1, _ = self.read()
        patches = [e for e in read1["entries"] if e["type"] == "PATCH_SUMMARY"]
        self.assertEqual(len(patches), 1)
        self.assertTrue(patches[0]["verified"])
        self.assertIn("[status=verified]", read1["rendered"])
        first_ts = patches[0]["first_ts"]

        second = self.note(
            "PATCH_SUMMARY",
            "files=a.py | idea=second | evidence=parser tests passed",
            delegation="T-101")
        read2, _ = self.read()
        patches = [e for e in read2["entries"] if e["type"] == "PATCH_SUMMARY"]
        self.assertEqual(len(patches), 1,
                         msg="same agent+delegation PATCH replaces the rendered entry")
        self.assertEqual(patches[0]["note_id"], second["note_id"])
        self.assertEqual(patches[0]["first_ts"], first_ts,
                         msg="replacement keeps the first-seen timestamp")
        self.assertEqual(patches[0]["replaced_ids"], [first["note_id"]])
        self.assertEqual(len(self.note_files()), 2,
                         msg="replaced patch files stay on disk (audit history)")

        grep_data, _ = self.grep(words="idea=first")
        self.assertEqual(grep_data["total"], 1,
                         msg="grep must still find the replaced old patch")
        self.assertEqual(grep_data["entries"][0]["note_id"], first["note_id"])

        all_data, _ = self.read(all_view=True)
        all_patches = [row for row in all_data["entries"]
                       if row["type"] == "PATCH_SUMMARY"]
        self.assertEqual(len(all_patches), 1,
                         msg="read --all is the admit view: the replaced patch is gone")
        self.assertEqual(all_patches[0]["note_id"], second["note_id"])

        self.note("FAIL", "idea=first segfaults on empty input", delegation="T-101")
        read3, _ = self.read()
        patches = [e for e in read3["entries"] if e["type"] == "PATCH_SUMMARY"]
        self.assertEqual(len(patches), 1)
        self.assertFalse(patches[0]["verified"],
                         msg="FAIL revokes the verified checkpoint")
        self.assertTrue(patches[0]["invalidated_by_fail"])
        self.assertEqual(patches[0]["local_failures"], 1)
        self.assertIn("status=invalidated", read3["rendered"])
        self.assertIn("local_failures=1", read3["rendered"])
        self.assertNotIn("status=verified", read3["rendered"])

        third = self.note(
            "PATCH_SUMMARY",
            "files=a.py | idea=third | evidence=parser tests passed",
            delegation="T-101")
        read4, _ = self.read()
        patches = [e for e in read4["entries"] if e["type"] == "PATCH_SUMMARY"]
        self.assertEqual(len(patches), 1)
        self.assertEqual(patches[0]["note_id"], third["note_id"])
        self.assertEqual(patches[0]["first_ts"], first_ts)
        self.assertEqual(patches[0]["local_failures"], 1,
                         msg="a new PATCH inherits the delegation's FAIL count")
        self.assertTrue(patches[0]["verified"])

        self.note("FAIL", "unrelated failure", delegation="T-102")
        read5, _ = self.read()
        patches = [e for e in read5["entries"] if e["type"] == "PATCH_SUMMARY"]
        self.assertEqual(patches[0]["local_failures"], 1,
                         msg="a different delegation's FAIL must not leak")
        self.assertFalse(patches[0]["invalidated_by_fail"])

    def test_fail_invalidates_only_the_latest_patch(self):
        self.join_agent()
        self.note("PATCH_SUMMARY", "files=a.py | idea=older | evidence=tests passed",
                  delegation="T-201-a")
        latest = self.note("PATCH_SUMMARY",
                           "files=b.py | idea=newer | evidence=tests passed",
                           delegation="T-201-b")
        self.note("FAIL", "T-201-b approach breaks on unicode input",
                  delegation="T-201-b")
        read_data, _ = self.read()
        by_id = {row["note_id"]: row for row in read_data["entries"]}
        self.assertTrue(by_id[latest["note_id"]]["invalidated_by_fail"],
                        msg="a FAIL invalidates the latest PATCH of its own delegation")
        self.assertFalse(by_id[latest["note_id"]]["verified"],
                         msg="FAIL also revokes the verified checkpoint")
        self.assertEqual(by_id[latest["note_id"]]["local_failures"], 1)
        older = [row for row in read_data["entries"]
                 if row["type"] == "PATCH_SUMMARY"
                 and row["delegation_id"] == "T-201-a"][0]
        self.assertFalse(older["invalidated_by_fail"])
        self.assertTrue(older["verified"])
        self.assertEqual(older["local_failures"], 0,
                         msg="a FAIL only touches its own delegation")


# ======================================================================================
# 5. CLAIM TTL: advisory, filtered by read, retained by read --all
# ======================================================================================

class DedupeTests(BoardCLITestCase):
    def test_exact_content_dedupe_renders_xN_but_not_claims(self):
        for agent in ("A-test-01", "A-test-02", "A-test-03"):
            self.join_agent(agent=agent)
        for agent in ("A-test-01", "A-test-02", "A-test-03"):
            self.note("FACT", "the parser is stdlib only", agent=agent)
        self.note("CLAIM", "T-101 investigating lexer", agent="A-test-01")
        self.note("CLAIM", "T-102 investigating parser", agent="A-test-02")

        read_data, _ = self.read()
        fact_rows = [row for row in read_data["entries"] if row["type"] == "FACT"]
        self.assertEqual(len(fact_rows), 1,
                         msg="identical FACT content from 3 agents dedupes to one row")
        self.assertEqual(fact_rows[0]["dup"], 3)
        self.assertEqual(sorted(fact_rows[0]["agent_ids"]),
                         ["A-test-01", "A-test-02", "A-test-03"])
        self.assertIn("(x3)", read_data["rendered"])
        self.assertEqual(len([row for row in read_data["entries"]
                              if row["type"] == "CLAIM"]), 2,
                         msg="CLAIMs never participate in dedupe")
        self.assertEqual(read_data["deduped"], 2)

        all_data, _ = self.read(all_view=True)
        self.assertEqual(len([row for row in all_data["entries"]
                              if row["type"] == "FACT"]), 3,
                         msg="read --all keeps the raw duplicates (no dedupe)")


class ClaimTtlTests(BoardCLITestCase):
    def test_claim_ttl_filters_read_but_not_read_all(self):
        self.join_agent()
        expired = self.note("CLAIM", "T-101 in progress", ttl=0)
        self.assertIsNotNone(expired["expires_at"])
        read_data, _ = self.read()
        self.assertNotIn("T-101 in progress", read_data["rendered"])
        self.assertEqual(read_data["expired_filtered"], 1)
        all_data, _ = self.read(all_view=True)
        self.assertIn("T-101 in progress", all_data["rendered"])
        self.assertTrue(any(row["type"] == "CLAIM" for row in all_data["entries"]))
        self.assertEqual(all_data["expired_filtered"], 0,
                         msg="read --all must not filter expired claims")

        live = self.note("CLAIM", "T-102 live claim", ttl=10)
        read_live, _ = self.read()
        self.assertIn("T-102 live claim", read_live["rendered"])
        self.assertIn("left", read_live["rendered"])
        # Force expiry deterministically instead of sleeping: a short --ttl plus
        # an immediate read is flaky under load because the CLI subprocess
        # itself can take more than a second to start.
        doc_path = self.notes_dir() / (live["note_id"] + ".json")
        doc = helpers.read_json_file(doc_path)
        doc["expires_at"] = "2000-01-01T00:00:00Z"
        helpers.write_json_file(doc_path, doc)
        read_after, _ = self.read()
        self.assertNotIn("T-102 live claim", read_after["rendered"])
        all_after, _ = self.read(all_view=True)
        self.assertIn("T-102 live claim", all_after["rendered"],
                      msg="expired claim data is retained, only hidden from read")

        result = self.board("note", "--type", "CLAIM", "--content", "bad ttl",
                            "--ttl", "-1", agent=self.AGENT)
        self.assert_failure(result, code="USAGE", exit_code=2)
        result = self.board("note", "--type", "CLAIM", "--content", "bad ttl",
                            "--ttl", "soon", agent=self.AGENT)
        self.assert_failure(result, code="USAGE", exit_code=2)


# ======================================================================================
# 6. cursor semantics: expired claims advance it, corrupt cursors degrade
# ======================================================================================

class CursorSemanticsTests(BoardCLITestCase):
    def test_expired_claim_still_advances_snapshot_cursor(self):
        self.join_agent()
        self.note("CLAIM", "expired claim", ttl=0)
        snap1, _ = self.snapshot()
        self.assertEqual(snap1["unread"], [],
                         msg="expired claim is filtered from the unread view")
        self.assertEqual(snap1["filtered_expired"], 1)
        self.assertEqual(snap1["cursor_after"], 1,
                         msg="cursor advances to the max RAW note id, not the max "
                             "selected id (fixes the Agensh rescan side effect)")
        snap2, _ = self.snapshot()
        self.assertEqual(snap2["cursor_before"], 1)
        self.assertEqual(snap2["unread"], [])

    def test_ack_is_monotonic(self):
        self.join_agent()
        self.note("FACT", "one")
        self.note("FACT", "two")
        data, _ = self.ack(5)
        self.assertEqual((data["cursor_before"], data["cursor_after"]), (0, 5))
        self.assertTrue(data["advanced"])
        data, _ = self.ack(2)
        self.assertEqual((data["cursor_before"], data["cursor_after"]), (5, 5))
        self.assertFalse(data["advanced"],
                         msg="ack must never move the cursor backwards")
        self.assertEqual(helpers.read_json_file(self.cursor_path())["cursor"], 5)
        result = self.board("ack", "--cursor", "abc", agent=self.AGENT)
        self.assert_failure(result, code="USAGE", exit_code=2)

    def test_corrupt_cursor_degrades_instead_of_pretending_empty(self):
        self.join_agent()
        self.note("FACT", "unread after corrupt cursor")
        path = self.cursor_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{ this is not json", encoding="utf-8")
        data, _ = self.snapshot()
        self.assertTrue(data["board_degraded"])
        self.assertIn("board_degraded", data["rendered"],
                      msg="a degraded view must be labelled, not reported as empty")
        self.assertEqual([row["type"] for row in data["unread"]], ["FACT"],
                         msg="a corrupt cursor is treated as 0 so nothing is lost")
        self.assertEqual(data["cursor_before"], 0)
        repaired = helpers.read_json_file(path)
        self.assertEqual(repaired["cursor"], data["cursor_after"])

    def test_bad_note_file_is_skipped_and_counted(self):
        self.join_agent()
        self.note("FACT", "good note")
        bad = self.notes_dir() / "N-000999.json"
        bad.write_text("{ not json", encoding="utf-8")
        read_data, _ = self.read()
        self.assertIn("good note", read_data["rendered"])
        self.assertEqual(read_data["skipped_files"], 1)
        self.assertTrue(read_data["board_degraded"])
        self.assertIn("board_degraded", read_data["rendered"])

        snap_data, _ = self.snapshot()
        self.assertTrue(snap_data["board_degraded"])
        self.assertIn("board_degraded", snap_data["rendered"])
        self.assertFalse(self.cursor_path().exists(),
                         msg="the cursor must not advance while files are unreadable "
                             "(at-least-once delivery)")
        self.assertEqual(snap_data["cursor_after"], snap_data["cursor_before"])


# ======================================================================================
# 7. grep: boolean grammar, literals, types, limits, caps
# ======================================================================================

class GrepTests(BoardCLITestCase):
    def setUp(self):
        super().setUp()
        self.join_agent()

    def test_boolean_priority_parentheses_and_literal_spaces(self):
        self.note("FACT", "alpha gamma")
        self.note("FACT", "beta gamma")
        self.note("OBSERVED", "alpha x")
        self.note("FAIL", "null pointer crash")

        data, _ = self.grep(words="alpha|beta&gamma")
        self.assertEqual(data["total"], 3,
                         msg="& binds tighter than |: alpha matches too")
        data, _ = self.grep(words="(alpha|beta)&gamma")
        self.assertEqual(data["total"], 2,
                         msg="parenthesised OR then AND must differ from the default")
        data, _ = self.grep(words="null pointer")
        self.assertEqual(data["total"], 1,
                         msg="spaces inside a term are literal")
        data, _ = self.grep(words="null")
        self.assertEqual(data["total"], 1)
        data, _ = self.grep(words="gamma", types="FAIL")
        self.assertEqual(data["total"], 0)
        data, _ = self.grep(types="FAIL")
        self.assertEqual(data["total"], 1)
        data, _ = self.grep(types="FAIL|OBSERVED")
        self.assertEqual(data["total"], 2)

        self.note("FACT", "100%_literal under_score")
        data, _ = self.grep(words="100%_literal")
        self.assertEqual(data["total"], 1,
                         msg="% and _ are literal Python substrings, not LIKE wildcards")

    def test_query_syntax_errors(self):
        # NOTE: "alpha beta" is a single literal term (spaces inside a term are
        # literal, ported from Agensh gquery.py); missing operators are only
        # detected between adjacent factors such as "alpha(beta)".
        for expr in ("()", "(alpha", "alpha)", "alpha(beta)", "&alpha", "alpha|"):
            with self.subTest(expr=expr):
                result = self.board("grep", "--words", expr, agent=False)
                self.assert_failure(result, code="QUERY_INVALID", exit_code=2,
                                    note="invalid --words must be QUERY_INVALID(2)")
        data, _ = self.grep(words="alpha beta")
        self.assertEqual(data["total"], 0,
                         msg="a space inside a term is literal, not an AND")
        result = self.board("grep", agent=False)
        self.assert_failure(result, code="QUERY_INVALID", exit_code=2,
                            note="words+types both empty would return the whole board")
        result = self.board("grep", "--words", "x", "--types", "NOPE", agent=False)
        self.assert_failure(result, code="QUERY_INVALID", exit_code=2)
        result = self.board("grep", "--words", "x", "--types", "FAIL(FACT)",
                            agent=False)
        self.assert_failure(result, code="QUERY_INVALID", exit_code=2)
        many = " | ".join("term%d" % index for index in range(51))
        result = self.board("grep", "--words", many, agent=False)
        self.assert_failure(result, code="QUERY_INVALID", exit_code=2,
                            note="more than 50 terms must be rejected")
        result = self.board("grep", "--words", "x", "--since", "not-a-date",
                            agent=False)
        self.assert_failure(result, exit_code=2)

    def test_total_returned_truncated_and_limit_clamping(self):
        for index in range(5):
            self.note("FACT", "match number %d" % index)
        data, _ = self.grep(words="match", limit=2)
        self.assertEqual(data["total"], 5)
        self.assertEqual(data["returned"], 2)
        self.assertTrue(data["truncated"])
        self.assertEqual(data["limit"], 2)
        self.assertFalse(data["limit_clamped"])
        self.assertEqual([row["note_id"] for row in data["entries"]],
                         ["N-000004", "N-000005"],
                         msg="limit keeps the newest matches, rendered oldest-first")

        data, _ = self.grep(words="match", limit=501)
        self.assertEqual(data["limit"], 500)
        self.assertTrue(data["limit_clamped"])
        self.assertEqual(data["returned"], 5)
        self.assertFalse(data["truncated"])

        data, _ = self.grep(words="match", limit=0)
        self.assertEqual(data["limit"], 1)
        self.assertTrue(data["limit_clamped"])
        self.assertEqual(data["returned"], 1)

        result = self.board("grep", "--words", "match", "--limit", "abc", agent=False)
        self.assert_failure(result, code="USAGE", exit_code=2)

        data, _ = self.grep(words="match", since="2999-01-01")
        self.assertEqual(data["total"], 0)

    def test_grep_scans_full_history_beyond_window(self):
        self._write_filler_notes(2001)
        data, _ = self.grep(words="needle")
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["entries"][0]["note_id"], "N-000001")
        self.assertEqual(data["scanned_notes"], 2001)

    def _write_filler_notes(self, total):
        for number in range(1, total + 1):
            self.write_raw_note(number, {
                "note_id": "N-%06d" % number,
                "project_id": self.project,
                "agent_id": self.AGENT,
                "client": "other",
                "session_id": "",
                "ts": "2026-01-01T00:00:00Z",
                "type": "FACT",
                "content": ("needle only here" if number == 1
                            else "filler note %d" % number),
                "delegation_id": None,
                "expires_at": None,
                "detail": None,
                "dedup_key": "0" * 64,
                "truncated": False,
                "original_length": 20,
                "schema_version": 1,
                "version": 1,
            })


# ======================================================================================
# 8. 2000-entry replay window vs full-history grep
# ======================================================================================

class ReplayWindowTests(BoardCLITestCase):
    def test_two_thousand_window_with_2001_notes(self):
        self.join_agent()
        for number in range(1, 2002):
            self.write_raw_note(number, {
                "note_id": "N-%06d" % number,
                "project_id": self.project,
                "agent_id": self.AGENT,
                "client": "other",
                "session_id": "",
                "ts": "2026-01-01T00:00:00Z",
                "type": "FACT",
                "content": ("needle first" if number == 1
                            else "filler %d" % number),
                "delegation_id": None,
                "expires_at": None,
                "detail": None,
                "dedup_key": "0" * 64,
                "truncated": False,
                "original_length": 20,
                "schema_version": 1,
                "version": 1,
            })
        read_data, _ = self.read()
        self.assertEqual(read_data["total_notes"], 2001)
        self.assertTrue(read_data["truncated_window"])
        self.assertEqual(read_data["window_entries"], 2000)
        self.assertEqual(len(read_data["entries"]), 2000)
        self.assertNotIn("needle first", read_data["rendered"],
                         msg="the oldest note (N-000001) must fall outside the window")
        self.assertEqual(read_data["skipped_files"], 0)

        grep_data, _ = self.grep(words="needle")
        self.assertEqual(grep_data["total"], 1,
                         msg="grep scans the full history, not just the window")
        self.assertEqual(grep_data["entries"][0]["note_id"], "N-000001")


# ======================================================================================
# 9. detail files + unfold
# ======================================================================================

class UnfoldTests(BoardCLITestCase):
    def test_unfold_detail_unknown_and_no_new_notes(self):
        self.join_agent()
        detail_file = self.home / "drafts" / "detail-two.txt"
        helpers.write_text_file(detail_file, "full detail two\nsecond line\n")
        first = self.note("OBSERVED", "first observation",
                          detail_text="full detail one")
        second = self.note("FACT", "second fact", detail_file=detail_file)
        self.assertIsNotNone(first["detail"])
        self.assertEqual(first["detail"]["path"],
                         "board/notes/detail/%s.txt" % first["note_id"])
        self.assertEqual(first["detail"]["bytes"], len("full detail one".encode("utf-8")))
        self.assertEqual(first["detail"]["sha256"],
                         helpers.sha256_of(self.project_dir()
                                           / "board" / "notes" / "detail"
                                           / ("%s.txt" % first["note_id"]))[0])
        self.assertTrue((self.project_dir() / "board" / "notes" / "detail"
                         / ("%s.txt" % second["note_id"])).is_file())
        lib = helpers.require_swarmlib()
        for doc in self.note_docs():
            self.assertEqual(lib.validate_doc("note", doc), [],
                             msg="detail-bearing note files must satisfy the schema")

        read_data, _ = self.read()
        self.assertIn("[Unfoldable: %s OBSERVED first observation"
                      % first["note_id"], read_data["rendered"])
        self.assertNotIn("full detail one", read_data["rendered"],
                         msg="detail text must not leak into the gist view")

        data, _ = self.unfold("%s,%s,N-000999,BOGUS"
                              % (first["note_id"], second["note_id"]))
        self.assertEqual(data["resolved"], [first["note_id"], second["note_id"]])
        self.assertEqual(data["unknown"], ["N-000999", "BOGUS"])
        self.assertIn("full detail one", data["rendered"])
        self.assertIn("full detail two", data["rendered"])
        self.assertIn("\u4e0d\u56de\u6d41", data["rendered"],
                      msg="unfold must say the expansion is not published back")
        self.assertEqual(data["dropped_over_cap"], [])
        self.assertEqual(len(self.note_files()), 2,
                         msg="unfold must not create or modify notes")

        labels = ["N-%06d" % number for number in range(1, 102)]
        data, _ = self.unfold(",".join(labels))
        self.assertEqual(len(data["labels"]), 100)
        self.assertEqual(data["dropped_over_cap"], labels[100:])
        self.assertEqual(len(data["resolved"]) + len(data["unknown"]), 100)

        result = self.board("unfold", "--labels", ",,,", agent=False)
        self.assert_failure(result, code="USAGE", exit_code=2)

        result = self.board("note", "--type", "FACT", "--content", "x",
                            "--detail-file", str(self.home / "missing-detail.txt"),
                            agent=self.AGENT)
        self.assert_failure(result, code="NOT_FOUND", exit_code=4)
        self.assertEqual(len(self.note_files()), 2)


# ======================================================================================
# 10/11. identity, compatibility, corrupt files
# ======================================================================================

class IdentityAndCompatibilityTests(BoardCLITestCase):
    def test_unregistered_agent_rejected_but_read_works_anonymously(self):
        result = self.board("note", "--type", "FACT", "--content", "hi",
                            agent="A-ghost-99")
        self.assert_failure(result, code="AGENT_NOT_FOUND", exit_code=4)
        result = self.board("snapshot", agent="A-ghost-99")
        self.assert_failure(result, code="AGENT_NOT_FOUND", exit_code=4)
        result = self.board("ack", "--cursor", "1", agent="A-ghost-99")
        self.assert_failure(result, code="AGENT_NOT_FOUND", exit_code=4)
        self.assertEqual(self.note_files(), [])

        result = self.board("read", agent=False)
        self.assert_ok(result, "board")
        result = self.board("grep", "--words", "hi", agent=False)
        self.assert_ok(result, "board")
        result = self.board("unfold", "--labels", "N-000001", agent=False)
        self.assert_ok(result, "board")

        self.join_agent()
        data = self.note("FACT", "now allowed")
        self.assertEqual(data["status"], "admitted")

    def test_unknown_fields_and_missing_optional_fields_are_tolerated(self):
        self.join_agent()
        self.write_raw_note(1, {
            "note_id": "N-000001",
            "project_id": self.project,
            "agent_id": self.AGENT,
            "client": "other",
            "session_id": "",
            "ts": helpers.utc_ts(),
            "type": "FAIL",
            "content": "legacy failure note without optional fields",
            "future_field": {"unknown": True},
            "schema_version": 1,
        })
        read_data, _ = self.read()
        self.assertIn("legacy failure note", read_data["rendered"])
        self.assertEqual(read_data["skipped_files"], 0)
        self.assertFalse(read_data["board_degraded"])
        self.assertEqual(read_data["entries"][0]["type"], "FAIL")


# ======================================================================================
# 12. schemas/note.schema.json
# ======================================================================================

class NoteSchemaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lib = helpers.require_swarmlib()
        helpers.require_schemas("note")

    def valid_doc(self):
        return {
            "note_id": "N-000001",
            "project_id": "P-board-test-000001",
            "agent_id": "A-test-01",
            "client": "other",
            "session_id": "sess-1",
            "ts": "2026-01-01T00:00:00Z",
            "type": "PATCH_SUMMARY",
            "content": "files=a.py | idea=b | evidence=12 passed",
            "delegation_id": "T-101",
            "expires_at": None,
            "detail": {
                "path": "board/notes/detail/N-000001.txt",
                "bytes": 21,
                "sha256": "a" * 64,
            },
            "dedup_key": "b" * 64,
            "truncated": False,
            "original_length": 43,
            "schema_version": 1,
            "version": 1,
        }

    def errors(self, doc):
        return self.lib.validate_doc("note", doc)

    def test_valid_note_document_accepted(self):
        self.assertEqual(self.errors(self.valid_doc()), [])

    def test_schema_rejects_bad_variants(self):
        cases = {}
        doc = self.valid_doc()
        doc["note_id"] = "X-1"
        cases["note_id"] = doc
        doc = self.valid_doc()
        doc["type"] = "GOSSIP"
        cases["type"] = doc
        doc = self.valid_doc()
        doc["surprise"] = True
        cases["extra"] = doc
        doc = self.valid_doc()
        del doc["content"]
        cases["missing_content"] = doc
        doc = self.valid_doc()
        doc["ts"] = "2026-01-01 00:00:00"
        cases["ts"] = doc
        doc = self.valid_doc()
        doc["dedup_key"] = "not-a-hash"
        cases["dedup_key"] = doc
        doc = self.valid_doc()
        doc["detail"]["path"] = "C:/abs/detail.txt"
        cases["detail_path"] = doc
        doc = self.valid_doc()
        doc["content"] = "x" * 301
        cases["content_cap"] = doc
        for name, candidate in cases.items():
            with self.subTest(case=name):
                self.assertTrue(self.errors(candidate),
                                msg="schemas/note.schema.json accepted bad case %r" % name)

    def test_schema_top_level_additional_properties_false(self):
        schema = self.lib.load_schema("note")
        self.assertIs(schema.get("additionalProperties"), False)
        self.assertIn("^N-[0-9]{3,}$", json.dumps(schema))


# ======================================================================================
# source hygiene for the new files (parity with SourceHygieneTests)
# ======================================================================================

class BoardSourceHygieneTests(unittest.TestCase):
    def test_board_files_are_utf8_without_bom_or_tabs(self):
        root = helpers.SKILL_ROOT
        for relpath in ("scripts/board.py", "schemas/note.schema.json"):
            with self.subTest(path=relpath):
                raw = (root / relpath).read_bytes()
                self.assertFalse(raw.startswith(b"\xef\xbb\xbf"),
                                 msg="%s must be UTF-8 without BOM" % relpath)
                text = raw.decode("utf-8")
                self.assertNotIn("\t", text, msg="%s must not contain tabs" % relpath)
                if relpath.endswith(".py"):
                    compile(text, relpath, "exec")


if __name__ == "__main__":
    unittest.main(verbosity=2)
