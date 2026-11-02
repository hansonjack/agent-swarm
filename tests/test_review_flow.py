"""Regression tests for the remaining P2 review fixes (F-04..F-08, P2-4).

Derived from the 2026-11-02 review reports:

* F-04 — ``--goal-file`` had two readers: ``enter`` used the raw file bytes
  while ``create``/``search``/``update`` JSON-parsed the same file, so one goal
  file produced two ``goal_key``s (project split); a non-UTF-8 file escaped as
  ``UnicodeDecodeError`` (exit 6) instead of a clear usage error (exit 2).
* F-05 — a creator that crashed between ``mkdir`` and the ``PROJECT.json``
  publish left the deterministic project directory permanently poisoned (every
  later ``enter`` waited 5 s and exited 3, requiring manual deletion). Creation
  is now guarded by an ``O_EXCL`` marker and is recoverable.
* F-06 — ``swarm.py verify-share`` never tested hard-link support although
  ``create_json_exclusive`` depends on ``os.link()`` for crash-consistent
  atomic create; the self-test now runs and certifies a hardlink check.
* F-07 — ``enter --follow`` reused the entry-time PROJECT.json snapshot, so a
  project completed (``--force``) during the follow kept receiving claims.
  Every poll now re-reads the board/project and stops on completion.
* F-08 — failed ``--task`` claims were retried every poll and ``claim_errors``
  grew without bound (megabyte responses); the list is now deduped and capped.
* P2-4 — the 486-line ``cmd_enter`` had its option validation, project
  resolution, initial claim and follow loop extracted into testable helpers
  (this file covers the two pure helpers directly).

Run from the skill root::

    python -m unittest discover -s tests -p "test_review_flow.py" -v
"""
from __future__ import annotations

import errno
import json
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

try:
    import helpers
except ImportError:  # pragma: no cover - direct execution from tests/
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import helpers

sys.path.insert(0, str(helpers.SCRIPTS_DIR))

try:  # pragma: no cover - engine missing -> skipped loudly below
    import swarmlib as lib  # noqa: E402
except Exception:
    lib = None

try:  # pragma: no cover
    import discover_project as discover_mod  # noqa: E402
except Exception:
    discover_mod = None

try:  # pragma: no cover
    import swarm as swarm_mod  # noqa: E402
except Exception:
    swarm_mod = None


def _require_lib(testcase):
    if lib is None:
        testcase.skipTest("blocked: scripts/swarmlib.py missing")


def _require_discover(testcase):
    if discover_mod is None:
        testcase.skipTest("blocked: scripts/discover_project.py missing/unimportable")


def _require_swarm(testcase):
    if swarm_mod is None:
        testcase.skipTest("blocked: scripts/swarm.py missing/unimportable")


def _task_draft(**overrides):
    draft = {
        "title": "Review flow probe task",
        "type": "implementation",
        "objective": "Produce the verified artifact described by this task.",
        "inputs": [],
        "outputs": ["artifacts/review-flow-probe.md"],
        "dependencies": [],
        "acceptance_criteria": ["artifacts/review-flow-probe.md exists"],
        "required_capabilities": ["implementation"],
        "estimated_cost": 1,
        "priority": 50,
        "benefit": 50,
        "risk_level": "low",
    }
    draft.update(overrides)
    return draft


class ReviewFlowCliCase(helpers.SwarmTestCase):
    """CLI-level regression tests; one temp swarm home per test."""

    CAPS = "implementation,verification"
    GOAL = "Review flow: deterministic entry, recoverable creation, bounded follow."

    def setUp(self):
        super().setUp()
        self.assert_ok(self.cli("init_swarm.py", "init", project=False),
                       "init_swarm")

    # -- helpers ------------------------------------------------------------------

    def enter(self, *args, agent=None, client="other"):
        return self.cli("discover_project.py", "enter", *args, project=False,
                        agent=agent, client=client)

    def enter_ok(self, *args, agent=None, client="other"):
        return self.assert_ok(self.enter(*args, agent=agent, client=client),
                              "discover_project")

    def create_task(self, project_id, *, ready=True, agent=None, **overrides):
        path = self.write_json(self.next_draft_path("task"), _task_draft(**overrides))
        args = ["validate_task.py", "create", "--file", str(path),
                "--dedup-mode", "off"]
        if ready:
            args.append("--ready")
        body = self.assert_ok(self.cli(*args, project=project_id, agent=agent),
                              "validate_task")
        return helpers.find_first_key(body, "task_id")

    def claim_task(self, project_id, task_id, *, lease="300", agent=None):
        return self.assert_ok(
            self.cli("claim_task.py", "claim", "--task", task_id,
                     "--lease", lease, project=project_id, agent=agent),
            "claim_task")

    def project_dir_of(self, project_id):
        return helpers.project_dir(self.home, project_id)

    def goal_project_id(self, statement):
        return lib.deterministic_project_id(statement)

    # -- F-04: goal-file readers are unified --------------------------------------

    def test_json_goal_file_identity_matches_create_and_search(self):
        """The same JSON goal file must not split enter vs create/search."""
        _require_lib(self)
        document = {
            "statement": "Unify the goal-file reader so entry and create agree.",
            "deliverables": ["scripts/discover_project.py"],
            "acceptance_criteria": ["one goal identity per file"],
        }
        goal_path = self.write_json(self.home / "drafts" / "shared-goal.json",
                                    document)
        body = self.enter_ok("--goal-file", str(goal_path),
                             "--capabilities", self.CAPS, agent="A-goalfile-01")
        data = body["data"]
        expected = self.goal_project_id(document["statement"])
        self.assertEqual(data["project_id"], expected,
                         msg="F-04: enter --goal-file must hash the JSON "
                             "statement, not the raw file bytes; expected %s got %s"
                             % (expected, data["project_id"]))
        self.assertEqual(data["action"], "created")

        created = self.assert_ok(
            self.cli("discover_project.py", "create", "--name", "Shared goal file",
                     "--goal-file", str(goal_path), project=False,
                     agent="A-goalfile-02"),
            "discover_project")
        self.assertEqual(created["data"].get("action"), "reused",
                         msg="F-04: create --goal-file on the enter project must "
                             "reuse it instead of creating a split project")
        self.assertEqual(created["project_id"], expected)

        searched = self.assert_ok(
            self.cli("discover_project.py", "search", "--goal-file",
                     str(goal_path), project=False),
            "discover_project")
        candidate_ids = [row.get("project_id")
                         for row in searched["data"].get("candidates") or []]
        self.assertIn(expected, candidate_ids,
                      msg="F-04: search --goal-file must find the enter project")

    def test_plain_text_goal_file_is_still_used_verbatim(self):
        """A15.1 raw user-message file (non-JSON) keeps byte-identical identity."""
        _require_lib(self)
        statement = "Plain text goal files are the verbatim user message."
        goal_path = self.home / "drafts" / "raw-goal.txt"
        goal_path.parent.mkdir(parents=True, exist_ok=True)
        goal_path.write_text(statement + "\n", encoding="utf-8")
        body = self.enter_ok("--goal-file", str(goal_path),
                             "--capabilities", self.CAPS, agent="A-raw-01")
        self.assertEqual(body["data"]["project_id"],
                         self.goal_project_id(statement),
                         msg="A15.1: a non-JSON --goal-file is the raw goal text")

    def test_non_utf8_goal_file_exits_2_everywhere(self):
        """F-04: a non-UTF-8 goal file is a usage error (exit 2), not exit 6."""
        home = self.home
        bad = home / "drafts" / "bad-goal.bin"
        bad.parent.mkdir(parents=True, exist_ok=True)
        bad.write_bytes(b"\xff\xfe\x00\x80 not utf-8 \xff")

        project_id = self.enter_ok("--goal-text", self.GOAL + " utf8 project",
                                   "--capabilities", self.CAPS,
                                   agent="A-utf8-00")["data"]["project_id"]

        invocations = [
            ("enter", ["discover_project.py", "enter", "--goal-file", str(bad),
                       "--capabilities", self.CAPS], None),
            ("create", ["discover_project.py", "create", "--name", "Bad utf8",
                        "--goal-file", str(bad)], None),
            ("search", ["discover_project.py", "search", "--goal-file",
                        str(bad)], None),
            ("update", ["discover_project.py", "update", "--goal-file",
                        str(bad)], project_id),
        ]
        for label, argv, project in invocations:
            with self.subTest(command=label):
                result = self.cli(*argv, project=(project if project else False))
                body = self.assert_failure(
                    result, code="SEMANTIC_INVALID", exit_codes=(2,),
                    note="F-04: %s --goal-file with non-UTF-8 bytes must be a "
                         "clear usage error" % label)
                self.assertIn("utf-8", body["error"]["message"].lower())
                self.assertNotIn("Traceback", result.stderr)

    def test_json_goal_file_without_statement_exits_2(self):
        _require_lib(self)
        path = self.write_json(self.home / "drafts" / "no-statement.json",
                               {"deliverables": ["x"]})
        result = self.enter("--goal-file", str(path), "--capabilities",
                            self.CAPS)
        body = self.assert_failure(result, code="SEMANTIC_INVALID",
                                   exit_codes=(2,))
        self.assertIn("statement", body["error"]["message"])

    # -- F-05: crashed creation is recoverable ------------------------------------

    def test_poisoned_empty_project_dir_recovers(self):
        """A directory created without PROJECT.json must heal, not exit 3."""
        _require_lib(self)
        statement = "A crashed creator left an empty project directory behind."
        project_id = self.goal_project_id(statement)
        pdir = self.project_dir_of(project_id)
        pdir.mkdir(parents=True)  # simulate mkdir without the publish
        self.assertFalse((pdir / "PROJECT.json").is_file())

        body = self.enter_ok("--goal-text", statement, "--capabilities",
                             self.CAPS, agent="A-heal-01")
        data = body["data"]
        self.assertEqual(data["project_id"], project_id)
        self.assertEqual(data["action"], "created",
                         msg="F-05: the recovering entrant completes creation")
        project_file = pdir / "PROJECT.json"
        self.assertTrue(project_file.is_file(),
                        msg="F-05: recovery publishes PROJECT.json")
        project = helpers.read_json_file(project_file)
        self.assertEqual(lib.validate_doc("project", project), [],
                         msg="F-05: the recovered PROJECT.json is schema-valid")
        self.assertEqual(project.get("goal_key"), lib.goal_key(statement))
        self.assertTrue((pdir / "GOAL.md").is_file(),
                        msg="F-05: recovery also scaffolds the project")
        self.assertEqual(helpers.count_events(pdir, "project.created"), 1)
        self.assertFalse(
            (self.home / "projects" / ".creating" / (project_id + ".json")).exists(),
            msg="F-05: the creation marker is cleaned up")

    def test_stale_creation_marker_is_taken_over(self):
        """A crashed creator's stale marker no longer blocks entry."""
        _require_lib(self)
        statement = "A stale creation marker must be taken over safely."
        project_id = self.goal_project_id(statement)
        pdir = self.project_dir_of(project_id)
        pdir.mkdir(parents=True)
        marker_dir = self.home / "projects" / ".creating"
        marker_dir.mkdir(parents=True, exist_ok=True)
        marker = marker_dir / (project_id + ".json")
        marker.write_text(json.dumps({
            "project_id": project_id,
            "agent_id": "A-dead-01",
            "created_at": "2020-01-01T00:00:00Z",
            "token": "deadbeef",
        }), encoding="utf-8")

        started = time.monotonic()
        data = self.enter_ok("--goal-text", statement, "--capabilities",
                             self.CAPS, agent="A-heal-02")["data"]
        elapsed = time.monotonic() - started
        self.assertEqual(data["action"], "created")
        self.assertLess(elapsed, 10.0,
                        msg="F-05: a stale marker is recovered without waiting "
                            "for the full creation lease")
        self.assertFalse(marker.exists(),
                         msg="F-05: the taken-over marker is removed")
        self.assertTrue((pdir / "PROJECT.json").is_file())

    def test_corrupt_creation_marker_is_dropped(self):
        """A corrupt marker file must not block entry for the whole lease."""
        _require_lib(self)
        statement = "A corrupt creation marker must not block recovery."
        project_id = self.goal_project_id(statement)
        pdir = self.project_dir_of(project_id)
        pdir.mkdir(parents=True)
        marker = self.home / "projects" / ".creating" / (project_id + ".json")
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("{ this is not json", encoding="utf-8")

        started = time.monotonic()
        data = self.enter_ok("--goal-text", statement, "--capabilities",
                             self.CAPS, agent="A-heal-03")["data"]
        self.assertEqual(data["action"], "created")
        self.assertLess(time.monotonic() - started, 10.0,
                        msg="F-05: a corrupt marker is dropped, not waited out")
        self.assertFalse(marker.exists())
        self.assertTrue((pdir / "PROJECT.json").is_file())

    # -- F-07: follow re-reads the project and stops on completion ----------------

    def test_follow_stops_when_project_completed(self):
        goal = ("Completion during follow: a follower must not claim work after "
                "the project is force-completed.")
        owner = "A-follow-owner"
        project_id = self.enter_ok("--goal-text", goal, "--capabilities",
                                   self.CAPS, agent=owner)["data"]["project_id"]
        task = self.create_task(project_id, agent=owner,
                                title="Late work that becomes claimable")
        self.claim_task(project_id, task, agent=owner)

        proc, argv = self.popen(
            "discover_project.py", "enter", "--goal-text", goal,
            "--capabilities", self.CAPS, "--claim", "--follow", "8",
            "--poll-interval", "2", project=False, agent="A-follow-waiter",
            client="qwen")
        time.sleep(2.5)  # let the follower enter its follow loop
        self.assert_ok(
            self.cli("discover_project.py", "update", "--status", "completed",
                     "--force", "--reason",
                     "operator closed the project during a follower wait",
                     project=project_id, agent=owner),
            "discover_project")
        # Tempt the follower: work becomes claimable right after completion.
        self.assert_ok(
            self.cli("claim_task.py", "release", "--task", task, "--reason",
                     "released after completion to tempt the follower",
                     project=project_id, agent=owner),
            "claim_task")

        result = self.finish(proc, argv)
        body = self.assert_ok(result, "discover_project",
                              note="F-07: follower exits 0 after completion")
        data = body["data"]
        self.assertEqual(data["action"], "completed",
                         msg="F-07: a completed project short-circuits the "
                             "follower instead of handing it work")
        self.assertIsNone(data["claimed"],
                          msg="F-07: the follower must not claim work from a "
                              "completed project")
        self.assertEqual(helpers.count_events(self.project_dir_of(project_id),
                                              "task.claimed", "A-follow-waiter"),
                         0)
        self.assertFalse(
            [path for path in helpers.live_claim_files(self.home, project_id)
             if helpers.read_json_file(path).get("agent_id") == "A-follow-waiter"],
            msg="F-07: no live claim is left behind by the follower")

    # -- F-08: claim_errors are deduped and capped --------------------------------

    def test_follow_claim_errors_are_deduped_and_capped(self):
        _require_discover(self)
        goal = "Claim error bound: a failing requested task must not balloon."
        owner = "A-errors-owner"
        project_id = self.enter_ok("--goal-text", goal, "--capabilities",
                                   self.CAPS, agent=owner)["data"]["project_id"]
        task = self.create_task(project_id, agent=owner,
                                title="Only task, claimed to remove candidates")
        self.claim_task(project_id, task, agent=owner)

        result = self.cli(
            "discover_project.py", "enter", "--goal-text", goal,
            "--capabilities", self.CAPS, "--claim", "--task", "T-999",
            "--follow", "3", "--poll-interval", "0.5", project=False,
            agent="A-errors-waiter", client="qwen")
        body = self.assert_ok(result, "discover_project")
        errors = body["data"].get("claim_errors") or []
        self.assertGreaterEqual(len(errors), 1,
                                msg="F-08: the failing requested claim is reported")
        self.assertLessEqual(
            len(errors), discover_mod.ENTER_CLAIM_ERRORS_MAX,
            msg="F-08: claim_errors must be capped; got %d rows" % len(errors))
        keys = [(row.get("task_id"), row.get("code")) for row in errors]
        self.assertEqual(len(keys), len(set(keys)),
                         msg="F-08: claim_errors must be deduped, got %r" % (keys,))
        self.assertLess(len(result.stdout), 200000,
                        msg="F-08: a short follow must not produce a megabyte "
                            "response; stdout=%d bytes" % len(result.stdout))
        self.assertEqual(helpers.count_events(self.project_dir_of(project_id),
                                              "task.claimed", "A-errors-waiter"), 0)

    # -- F-06: verify-share certifies hardlink publish ----------------------------

    def test_verify_share_reports_hardlink_check(self):
        _require_swarm(self)
        result = self.cli("swarm.py", "verify-share", "--concurrency", "2",
                          project=False)
        if result.returncode == 0:
            data = self.assert_ok(result, "swarm")["data"]
            rows = {row["name"]: row for row in data.get("checks") or []}
            self.assertIn("hardlink_atomic_publish", rows,
                          msg="F-06: verify-share must test hard-link support")
            self.assertIs(rows["hardlink_atomic_publish"]["ok"], True)
        else:
            body = self.assert_failure(result, code="SHARE_CHECK_FAILED",
                                       exit_codes=(2,))
            rows = {row["name"]: row
                    for row in (body.get("error", {}).get("details") or {})
                    .get("checks") or []}
            self.assertIn("hardlink_atomic_publish", rows,
                          msg="F-06: a failed run still reports the hardlink check")
            self.assertIs(rows["hardlink_atomic_publish"]["ok"], False)


class ReviewFlowUnitCase(unittest.TestCase):
    """In-process tests for the extracted helpers (P2-4) and F-06 fallback."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agent-swarm-review-flow-"))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    # -- P2-4: extracted cmd_enter helpers ---------------------------------------

    def test_parse_enter_options_defaults(self):
        _require_discover(self)
        args = types.SimpleNamespace(
            claim=False, capabilities=None, max_concurrency=None,
            wait_plan=0.0, lease=None, follow=0.0, poll_interval=None,
            pick="score", top_k=5, jitter_ms=0, seed=None, role=None,
            parent_agent=None, task=None)
        options = discover_mod._parse_enter_options(args)
        self.assertEqual(options["capabilities"], [])
        self.assertIsNone(options["max_concurrency"])
        self.assertEqual(options["strategy"], "score")
        self.assertEqual(options["top_k"], 5)
        self.assertEqual(options["follow"], 0.0)
        self.assertIsNone(options["requested_task"])

    def test_parse_enter_options_rejects_claim_without_capabilities(self):
        _require_discover(self)
        args = types.SimpleNamespace(
            claim=True, capabilities="", max_concurrency=None, wait_plan=0.0,
            lease=None, follow=0.0, poll_interval=None, pick="score",
            top_k=5, jitter_ms=0, seed=None, role=None, parent_agent=None,
            task=None)
        with self.assertRaises(lib.SwarmError) as caught:
            discover_mod._parse_enter_options(args)
        self.assertEqual(caught.exception.code, "CAPABILITIES_REQUIRED")
        self.assertEqual(caught.exception.exit_code, 2)

    def test_parse_enter_options_validates_task_id(self):
        _require_discover(self)
        args = types.SimpleNamespace(
            claim=True, capabilities="implementation", max_concurrency=None,
            wait_plan=0.0, lease=None, follow=0.0, poll_interval=None,
            pick="score", top_k=5, jitter_ms=0, seed=None, role=None,
            parent_agent=None, task="not-a-task")
        with self.assertRaises(lib.SwarmError) as caught:
            discover_mod._parse_enter_options(args)
        self.assertEqual(caught.exception.code, "SEMANTIC_INVALID")
        self.assertEqual(caught.exception.exit_code, 2)

    def test_add_claim_errors_dedupes_and_caps(self):
        _require_discover(self)
        errors = []
        for index in range(50):
            discover_mod._add_claim_errors(errors, {
                "task_id": "T-%03d" % index, "code": "CLAIM_TAKEN",
                "message": "held by another agent"})
        self.assertEqual(len(errors), discover_mod.ENTER_CLAIM_ERRORS_MAX,
                         msg="F-08: _add_claim_errors caps the response list")
        discover_mod._add_claim_errors(errors, {
            "task_id": "T-000", "code": "CLAIM_TAKEN", "message": "dup"})
        self.assertEqual(len(errors), discover_mod.ENTER_CLAIM_ERRORS_MAX)

        small = []
        discover_mod._add_claim_errors(small, [
            {"task_id": "T-001", "code": "CLAIM_TAKEN", "message": "a"},
            {"task_id": "T-001", "code": "CLAIM_TAKEN", "message": "a again"},
            {"task_id": "T-001", "code": "TASK_NOT_FOUND", "message": "b"},
        ])
        self.assertEqual(
            [(row["task_id"], row["code"]) for row in small],
            [("T-001", "CLAIM_TAKEN"), ("T-001", "TASK_NOT_FOUND")],
            msg="F-08: only distinct (task_id, code) rows are kept")

    # -- F-06: hardlink fallback is reported, not silently certified -------------

    def test_hardlink_check_reports_unsupported_filesystem(self):
        _require_swarm(self)
        base = self.tmp / "share"
        base.mkdir()
        with mock.patch("os.link", side_effect=OSError(
                errno.ENOTSUP, "Operation not supported")):
            ok, detail = swarm_mod._hardlink_check(base)
        self.assertIs(ok, False,
                      msg="F-06: unsupported hard links must not be certified")
        self.assertIn("not supported", detail)
        leftovers = sorted(path.name for path in base.iterdir())
        self.assertEqual(leftovers, [],
                         msg="F-06: the hardlink probe cleans up after itself")

    def test_verify_share_is_not_ok_without_hardlink_support(self):
        _require_swarm(self)
        home = self.tmp / "home"
        home.mkdir()
        with mock.patch("os.link", side_effect=OSError(
                errno.ENOTSUP, "Operation not supported")):
            data = swarm_mod._verify_share(home, 2)
        self.assertIs(data["ok"], False,
                      msg="F-06: ok:true must not be reported for an "
                          "uncertified hardlink dependency")
        rows = {row["name"]: row for row in data["checks"]}
        self.assertIn("hardlink_atomic_publish", rows)
        self.assertIs(rows["hardlink_atomic_publish"]["ok"], False)
        notes = " ".join(data["recommendations"]["notes"])
        self.assertIn("NOT supported", notes)
        self.assertIn("falls back", notes)
        self.assertFalse((home / ".share-check").exists(),
                         msg="F-06: verify-share still cleans up after itself")

    def test_hardlink_check_passes_on_local_filesystem(self):
        _require_swarm(self)
        base = self.tmp / "share-ok"
        base.mkdir()
        ok, detail = swarm_mod._hardlink_check(base)
        if not ok:
            self.skipTest("environment filesystem has no hard-link support: %s"
                          % detail)
        self.assertTrue(ok)
        self.assertEqual(sorted(path.name for path in base.iterdir()), [])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
