"""v1.3 first-in / last-out (先入后出): the first entrant leaves last.

Real runs exposed the defect behind this amendment:

* DSH created a project (``PROJECT.json.created_by``) and was therefore the
  first client in the swarm, but it ended its session while other clients were
  still working; the project was then stranded.
* In another project the DSH coordinator stopped right after claiming a task.

The user requirement is "whoever entered the swarm first must leave last", so
v1.3 adds an owner condition on top of the v1.2 session guard:

* ``swarmlib.first_entrant(project)`` = immutable ``created_by`` (NOT ``owner``,
  which may be reassigned), ``is_first_entrant(project, agent_id)`` and
  ``active_peers(pdir, agent_id, config)`` (registry ``status == active`` and not
  stale, self excluded);
* ``swarm.py session-guard`` keeps ``may_end`` true only for completed/archived
  projects and additionally makes it false for the first entrant while active
  peers remain; ``--force`` relaxes only that wait (no state is written);
* ``swarm.py status`` and both ``enter`` branches expose ``first_entrant`` /
  ``is_first_entrant``;
* ``swarmlib.SKILL_VERSION`` is ``1.5.0``.

CLI-level, one temp home per test; nothing touches the real ``~/.agent-swarm``.

Run from the skill root::

    python -m unittest discover -s tests -p "test_first_entrant.py" -v
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

try:
    import helpers
except ImportError:  # direct `python tests/test_first_entrant.py`
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import helpers


ALL_CAPS = "research,design,implementation,testing,integration,verification,documentation,operations"


class FirstEntrantTestCase(helpers.SwarmTestCase):
    """Shared temp-home setup: A-first creates/joins, A-second enters and claims.

    Every test starts from the same v1.3 scenario: a project created by
    ``A-first`` (so it is the first entrant) with one open task claimed by a
    live ``A-second`` peer. Tests force the project to ``completed`` only when
    they exercise the owner wait condition.
    """

    FIRST = "A-first"
    SECOND = "A-second"
    PROJECT_NAME = "First Entrant Last Out"
    GOAL = "Deliver a project whose first entrant must be the last client to leave."
    DEFAULT_TASK = {
        "title": "Deliver the first-entrant artifact",
        "type": "implementation",
        "objective": "Produce artifacts/report.md and cite concrete evidence.",
        "inputs": [],
        "outputs": ["artifacts/report.md"],
        "dependencies": [],
        "acceptance_criteria": ["artifacts/report.md exists with the expected content"],
        "required_capabilities": ["implementation"],
        "estimated_cost": 2,
        "priority": 50,
        "benefit": 60,
        "risk_level": "low",
    }

    def setUp(self):
        super().setUp()
        self.assert_ok(self.cli("init_swarm.py", "init", project=False,
                                agent=self.FIRST), "init_swarm")
        self.project = self.create_project()
        self.assert_ok(
            self.cli("discover_project.py", "join", "--capabilities", ALL_CAPS,
                     "--name", "first entrant", agent=self.FIRST),
            "discover_project")
        self.task_id = self.create_task()
        entered = self.assert_ok(self.enter_second(), "discover_project")
        self.enter_second_data = entered["data"]

    # -- setup helpers ---------------------------------------------------------------

    def create_project(self):
        body = self.assert_ok(
            self.cli("discover_project.py", "create", "--name", self.PROJECT_NAME,
                     "--goal-statement", self.GOAL, project=False,
                     agent=self.FIRST),
            "discover_project")
        project = body["data"]["project"]
        self.assertEqual(project["created_by"], self.FIRST,
                         msg="PROJECT.json.created_by must name the first entrant")
        return project["project_id"]

    def project_dir(self):
        return helpers.project_dir(self.home, self.project)

    def create_task(self):
        draft = json.loads(json.dumps(self.DEFAULT_TASK))
        path = self.write_json(self.next_draft_path("task"), draft)
        body = self.assert_ok(
            self.cli("validate_task.py", "create", "--file", str(path),
                     "--ready", "--dedup-mode", "off", agent=self.FIRST),
            "validate_task")
        task_id = helpers.find_first_key(body, "task_id")
        self.assertIsNotNone(task_id, msg="create did not return a task_id")
        return task_id

    def enter_second(self):
        """A-second joins via the real entry path and claims the open task."""
        return self.cli("discover_project.py", "enter", "--goal-text", self.GOAL,
                        "--claim", "--capabilities", ALL_CAPS, project=False,
                        agent=self.SECOND)

    def complete(self):
        return self.assert_ok(
            self.cli("discover_project.py", "update", "--status", "completed",
                     "--force", "--reason",
                     "v1.3 test: forced completion with a live peer claim",
                     agent=self.FIRST),
            "discover_project")

    # -- guard / state helpers -------------------------------------------------------

    def session_guard(self, *, assert_safe=False, force=False, agent=None):
        args = ["session-guard"]
        if assert_safe:
            args.append("--assert")
        if force:
            args.append("--force")
        return self.cli("swarm.py", *args, agent=agent)

    def second_agent_path(self):
        return self.project_dir() / "agents" / ("%s.json" % self.SECOND)

    def read_second_agent(self):
        return helpers.read_json_file(self.second_agent_path())

    def patch_second_agent(self, **changes):
        doc = self.read_second_agent()
        doc.update(changes)
        helpers.write_json_file(self.second_agent_path(), doc)
        return doc

    def status_row(self):
        body = self.assert_ok(self.cli("swarm.py", "status"), "swarm")
        for row in body["data"]["projects"]:
            if row["project_id"] == self.project:
                return body, row
        self.fail("status did not include project %s" % self.project)

    def owner_guard_failure(self):
        """Assert the first entrant is blocked and return the data payload."""
        body = self.assert_failure(
            self.session_guard(assert_safe=True, agent=self.FIRST),
            code="SESSION_NOT_SAFE", exit_code=helpers.EXIT_POLICY,
            note="the first entrant must stay while an active peer remains")
        data = body["error"]["details"]
        self.assertIs(data["may_end"], False)
        return data

    # ==================================================================================
    # owner wait condition (A/B)
    # ==================================================================================

    def test_owner_blocked_by_active_peer_after_completion(self):
        self.complete()
        data = self.owner_guard_failure()
        self.assertEqual(data["project_status"], "completed")
        self.assertIs(data["is_first_entrant"], True)
        self.assertEqual(data["first_entrant"], self.FIRST)
        self.assertEqual([peer["agent_id"] for peer in data["active_peers"]],
                         [self.SECOND])
        peer = data["active_peers"][0]
        self.assertEqual(peer["client"], "other")
        self.assertEqual(peer["role"], "coordinator")
        self.assertIn("last_seen", peer)
        joined = "；".join(data["next_actions"])
        for needle in ("owner", "最后退出", "active_peers", self.SECOND, "--force"):
            self.assertIn(needle, joined,
                          msg="owner next_actions must explain the wait: %r" % joined)
        self.assertIn("首个入群者", data["notice"])
        self.assertIn("最后退出", data["notice"])

    def test_plain_guard_reports_owner_fields_without_assert(self):
        self.complete()
        body = self.assert_ok(self.session_guard(agent=self.FIRST), "swarm")
        data = body["data"]
        self.assertIs(data["may_end"], False)
        self.assertIs(data["is_first_entrant"], True)
        self.assertEqual(data["first_entrant"], self.FIRST)
        self.assertEqual([peer["agent_id"] for peer in data["active_peers"]],
                         [self.SECOND])
        self.assertIn("active_peers", "；".join(data["next_actions"]))
        self.assertIn("首个入群者", data["notice"])

    def test_peer_may_end_after_completion(self):
        self.complete()
        body = self.assert_ok(
            self.session_guard(assert_safe=True, agent=self.SECOND), "swarm")
        data = body["data"]
        self.assertIs(data["may_end"], True)
        self.assertIs(data["is_first_entrant"], False)
        self.assertEqual(data["first_entrant"], self.FIRST)
        self.assertEqual([peer["agent_id"] for peer in data["active_peers"]],
                         [self.FIRST],
                         msg="a non-owner client may end even while the owner is alive")
        self.assertIn("可以结束会话", data["notice"])

    # ==================================================================================
    # owner wait is released when peers stop being active
    # ==================================================================================

    def test_owner_may_end_after_active_peer_goes_stale(self):
        self.complete()
        self.assertEqual(self.owner_guard_failure()["active_peers"][0]["agent_id"],
                         self.SECOND)
        self.patch_second_agent(last_seen=helpers.ts_seconds_ago(3600))
        body = self.assert_ok(
            self.session_guard(assert_safe=True, agent=self.FIRST), "swarm")
        data = body["data"]
        self.assertIs(data["may_end"], True)
        self.assertIs(data["is_first_entrant"], True)
        self.assertEqual(data["first_entrant"], self.FIRST)
        self.assertEqual(data["active_peers"], [],
                         msg="a stale peer stops blocking the first entrant")
        self.assertIn("可以结束会话", data["notice"])

    def test_owner_may_end_after_active_peer_left(self):
        self.complete()
        self.patch_second_agent(status="left")
        body = self.assert_ok(
            self.session_guard(assert_safe=True, agent=self.FIRST), "swarm")
        data = body["data"]
        self.assertIs(data["may_end"], True)
        self.assertEqual(data["active_peers"], [],
                         msg="status != active peers are not active peers")

    # ==================================================================================
    # --force: owner may end early, explicitly reported
    # ==================================================================================

    def test_owner_force_ends_early_and_reports_forced(self):
        self.complete()
        body = self.assert_ok(
            self.session_guard(assert_safe=True, force=True, agent=self.FIRST),
            "swarm")
        data = body["data"]
        self.assertIs(data["may_end"], True)
        self.assertIs(data["is_first_entrant"], True)
        self.assertEqual([peer["agent_id"] for peer in data["active_peers"]],
                         [self.SECOND],
                         msg="--force still reports the peers it bypassed")
        self.assertIn("强制", data["notice"])
        self.assertIn("--force", data["notice"])
        self.assertIn("--force", "；".join(data["next_actions"]))

    # ==================================================================================
    # pre-existing rules must not change
    # ==================================================================================

    def test_owner_still_blocked_before_completion(self):
        # No completion: the v1.2 rule (only completed/archived may end) applies,
        # and --force must NOT relax it.
        data = self.owner_guard_failure()
        self.assertEqual(data["project_status"], "active")
        self.assertIs(data["is_first_entrant"], True)
        self.assertIn("项目未完成", "；".join(data["next_actions"]))
        forced = self.assert_failure(
            self.session_guard(assert_safe=True, force=True, agent=self.FIRST),
            code="SESSION_NOT_SAFE", exit_code=helpers.EXIT_POLICY,
            note="--force only relaxes the owner wait, not the completion gate")
        self.assertIs(forced["error"]["details"]["may_end"], False)
        self.assertEqual(forced["error"]["details"]["project_status"], "active")

    # ==================================================================================
    # status + enter expose first_entrant / is_first_entrant
    # ==================================================================================

    def test_status_reports_first_entrant(self):
        body, row = self.status_row()
        self.assertEqual(row["first_entrant"], self.FIRST)
        self.assertEqual(row["status"], "active")
        for other in body["data"]["projects"]:
            if other["project_id"] != self.project:
                continue
        # first_entrant comes from immutable created_by, not from owner changes.
        project = helpers.read_project(self.home, self.project)
        project["owner"] = self.SECOND
        helpers.write_json_file(
            helpers.project_dir(self.home, self.project) / "PROJECT.json", project)
        _body, row = self.status_row()
        self.assertEqual(row["first_entrant"], self.FIRST,
                         msg="reassigning owner must not move first_entrant")

    def test_enter_responses_carry_first_entrant(self):
        # Active-project branch (from setUp): A-second is not the first entrant.
        data = self.enter_second_data
        self.assertNotEqual(data["action"], "completed")
        self.assertEqual(data["first_entrant"], self.FIRST)
        self.assertIs(data["is_first_entrant"], False)
        # Completed short-circuit branch: A-first is the first entrant.
        self.complete()
        body = self.assert_ok(
            self.cli("swarm.py", "enter", "--goal-text", self.GOAL,
                     project=False, agent=self.FIRST),
            "swarm")
        completed = body["data"]
        self.assertEqual(completed["action"], "completed")
        self.assertEqual(completed["wait_status"], "project_completed")
        self.assertEqual(completed["first_entrant"], self.FIRST)
        self.assertIs(completed["is_first_entrant"], True)

    def test_version_matches_library(self):
        body = self.assert_ok(self.cli("swarm.py", "version"), "swarm")
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
        import swarmlib as lib
        self.assertEqual(body["data"]["skill_version"], lib.SKILL_VERSION)


if __name__ == "__main__":
    unittest.main(verbosity=2)
