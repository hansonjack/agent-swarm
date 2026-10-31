"""Regression tests for the v1.1 hardening fixes derived from the audit.

Covers:
  * P1-7 crash consistency: create_json_exclusive publishes atomically and
    leaves no partial file / temp debris.
  * P2-1 event rate limit: exempt event types (task.completed, delivery.verified,
    ...) must not consume the rate budget of progress events.
  * P2-2 DEP_CYCLE: a dependency cycle surfaces a stable ``DEP_CYCLE`` code.
  * P0-1 (remainder): placeholder acceptance criteria (TBD/未验证/…) are
    rejected at task creation/update.

Run from the skill root::

    python -m unittest discover -s tests -p "test_hardening.py" -v
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

try:
    import helpers
except ImportError:  # pragma: no cover
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import helpers

sys.path.insert(0, str(helpers.SCRIPTS_DIR))
try:
    import swarmlib as lib  # noqa: E402
except Exception:  # pragma: no cover - engine missing
    lib = None


class AtomicExclusiveCreateTests(unittest.TestCase):
    def test_exclusive_create_is_atomic_and_leaves_no_temp_files(self):
        if lib is None:
            self.skipTest("blocked: scripts/swarmlib.py missing")
        tmpdir = Path(tempfile.mkdtemp(prefix="swarm-excl-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(str(tmpdir), True))
        target = tmpdir / "claim.json"
        doc = {"task_id": "T-001", "fencing_token": "1-abcdef01", "payload": "x" * 4096}
        lib.create_json_exclusive(target, doc)
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), doc,
                         msg="the published file must contain the complete payload")
        leftovers = [p.name for p in tmpdir.iterdir() if p.name != "claim.json"]
        self.assertEqual(leftovers, [], msg="temp files must be cleaned up: %r" % leftovers)
        with self.assertRaises(FileExistsError):
            lib.create_json_exclusive(target, {"task_id": "T-002"})
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), doc,
                         msg="a losing exclusive create must not overwrite the winner")
        leftovers = [p.name for p in tmpdir.iterdir() if p.name != "claim.json"]
        self.assertEqual(leftovers, [], msg="a losing create must clean its temp file too")


class HardeningCLITests(helpers.SwarmTestCase):
    def setUp(self):
        super().setUp()
        self.project = None
        self.assert_ok(self.cli("init_swarm.py", "init", project=False), "init_swarm")
        body = self.assert_ok(
            self.cli("discover_project.py", "create", "--name", "Hardening Project",
                     "--goal-statement", "Exercise audit hardening fixes.",
                     project=False),
            "discover_project")
        self.project = helpers.find_first_key(body, "project_id")
        self.assert_ok(self.cli("discover_project.py", "join", "--capabilities",
                                "research,implementation,testing"),
                       "discover_project")

    def task_draft(self, **overrides):
        draft = {
            "title": "Harden the engine",
            "type": "implementation",
            "objective": "Make the documented invariants actually hold.",
            "inputs": [],
            "outputs": ["artifacts/hardening.md"],
            "dependencies": [],
            "acceptance_criteria": ["the hardened invariant is covered by a test"],
            "required_capabilities": ["implementation"],
            "estimated_cost": 2,
            "priority": 50,
            "benefit": 60,
            "risk_level": "low",
        }
        draft.update(overrides)
        return draft

    def create(self, draft, dedup_mode="strict"):
        path = self.write_json(self.next_draft_path("task"), draft)
        return self.cli("validate_task.py", "create", "--file", str(path), "--ready",
                        "--dedup-mode", dedup_mode)

    # -- P2-2: stable DEP_CYCLE code --------------------------------------------

    def test_dependency_cycle_surfaces_dep_cycle_code(self):
        first = helpers.find_first_key(self.assert_ok(self.create(self.task_draft()), "validate_task"),
                                       "task_id")
        second = helpers.find_first_key(
            self.assert_ok(self.create(self.task_draft(
                title="Update the release runbook",
                objective="Rewrite the release runbook with the new rollout order.",
                outputs=["artifacts/release-runbook.md"],
                dependencies=[first]), dedup_mode="off"), "validate_task"),
            "task_id")
        patch = self.write_json(self.next_draft_path("patch"),
                                {"dependencies": [second]})
        result = self.cli("validate_task.py", "update", "--task", first,
                          "--file", str(patch), "--expect-version", "1")
        body = self.assert_failure(result, code="DEP_CYCLE", exit_codes=(2,),
                                   note="a cycle must surface the stable DEP_CYCLE code")
        self.assertIn("cycle", json.dumps(body, ensure_ascii=False).lower())

    # -- P0-1 remainder: placeholder acceptance criteria ------------------------

    def test_placeholder_acceptance_criteria_are_rejected(self):
        for criterion in ("TBD", "pending", "N/A", "-", "未验证", "待定"):
            result = self.create(self.task_draft(acceptance_criteria=[criterion]))
            self.assert_failure(result, exit_codes=(2,),
                                note="placeholder criterion %r must be rejected" % criterion)
            self.assertIn("placeholder", result.stdout_bytes.decode("utf-8", "replace").lower())

    def test_real_acceptance_criteria_are_accepted(self):
        result = self.create(self.task_draft(
            acceptance_criteria=["integration passes its tests", "documentation is written"]))
        self.assert_ok(result, "validate_task")

    # -- P2-1: exempt events do not consume the rate budget --------------------

    def test_exempt_events_do_not_consume_rate_budget(self):
        # Two non-exempt events already exist from setUp (project.created,
        # agent.joined), so the budget of 5 leaves room for exactly 3 progress
        # events. The 3 exempt task.completed events must not consume any slot.
        helpers.write_json_file(self.home / "swarm.config.json",
                                {"version": 1,
                                 "defaults": {"max_events_per_minute": 5}})
        # Re-init so the config is loaded into the home layout (idempotent).
        self.assert_ok(self.cli("init_swarm.py", "init", project=False), "init_swarm")
        for index in range(3):
            self.assert_ok(self.cli("publish_event.py", "emit", "--type", "task.completed",
                                    "--summary", "exempt %d" % index), "publish_event")
        # The 4th event of a limited type would fail; exempt events must not.
        self.assert_ok(self.cli("publish_event.py", "emit", "--type", "task.progress",
                                "--summary", "progress after exempt burst"), "publish_event")
        self.assert_ok(self.cli("publish_event.py", "emit", "--type", "task.progress",
                                "--summary", "second progress"), "publish_event")
        self.assert_ok(self.cli("publish_event.py", "emit", "--type", "task.progress",
                                "--summary", "third progress"), "publish_event")
        overflow = self.cli("publish_event.py", "emit", "--type", "task.progress",
                            "--summary", "fourth progress")
        self.assert_failure(overflow, code="BUDGET_EXCEEDED", exit_codes=(5,),
                            note="the 4th limited event in a minute must hit the rate limit")


if __name__ == "__main__":  # pragma: no cover
    unittest.main(verbosity=2)
