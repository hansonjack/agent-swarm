"""v1.2 project-completion gate, completed-read-only, session guard, liveness.

Real runs exposed the "one client ended early / declared done, the others kept
working" defect:

* ``update --status completed`` succeeded with a live claim and open tasks;
* after completion ``validate_task.py create`` still wrote T-009;
* ``enter`` a completed project returned ``action=joined`` / ``wait_status=blocked``
  instead of telling the agent to stop;
* a client that stopped mid-task left the project stuck, and ``swarm.py status``
  never reported ``stalled`` / ``orphaned_claims``.

Covered contract:
  * completion gate: non-terminal tasks / live claims / submitted deliveries
    refuse ``update --status completed`` with exit 2 ``PROJECT_NOT_COMPLETE``
    (categorized blockers); ``--force --reason`` bypasses it and is recorded;
  * completed projects are read-only: task create/update/transition, claim/
    renew/start/takeover and delivery submit/verify/reject exit 4
    ``PROJECT_COMPLETED``; release/handoff/status stay allowed; an explicit
    ``update --status active`` reopens the project for new work;
  * ``enter`` on a completed project short-circuits with ``action=completed``,
    ``wait_status=project_completed`` and a ``kind=completed`` nudge, creating no
    task and no claim;
  * ``swarm.py session-guard`` exposes ``may_end`` (true only for completed/
    archived) and ``--assert`` exits 5 ``SESSION_NOT_SAFE`` otherwise;
  * ``swarm.py status`` reports ``completion``, ``stalled``, ``orphaned_claims``
    and the top-level ``stalled_projects`` / ``completion_ready_projects``.

CLI-level, one temp home per test; nothing touches the real ``~/.agent-swarm``.

Run from the skill root::

    python -m unittest discover -s tests -p "test_completion.py" -v
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

try:
    import helpers
except ImportError:  # direct `python tests/test_completion.py`
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import helpers


ALL_CAPS = "research,design,implementation,testing,integration,verification,documentation,operations"


class CompletionGateTestCase(helpers.SwarmTestCase):
    """Shared temp-home setup plus small CLI helpers."""

    PROJECT_NAME = "Completion Gate Project"
    GOAL = "Deliver a project that may only be completed with an empty board."
    DEFAULT_TASK = {
        "title": "Deliver the completion-gate artifact",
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
        self.assert_ok(self.cli("init_swarm.py", "init", project=False), "init_swarm")
        self.project = self.create_project()
        self.assert_ok(self.cli("discover_project.py", "join", "--capabilities",
                                ALL_CAPS, "--name", "Completion agent"),
                       "discover_project")

    # -- setup helpers ---------------------------------------------------------------

    def create_project(self, agent=None):
        body = self.assert_ok(
            self.cli("discover_project.py", "create", "--name", self.PROJECT_NAME,
                     "--goal-statement", self.GOAL, project=False, agent=agent),
            "discover_project")
        project_id = helpers.find_first_key(body, "project_id")
        self.assertIsNotNone(project_id, msg="create did not return a project_id")
        return project_id

    def project_dir(self):
        return helpers.project_dir(self.home, self.project)

    # -- tasks / claims --------------------------------------------------------------

    def create_task(self, *, ready=False, agent=None, **overrides):
        title = overrides.get("title") or self.DEFAULT_TASK["title"]
        if "outputs" not in overrides:
            overrides["outputs"] = ["artifacts/report.md"]
        if "objective" not in overrides:
            overrides["objective"] = "Produce the verified artifact for: %s." % title
        draft = json.loads(json.dumps(self.DEFAULT_TASK))
        draft.update(overrides)
        path = self.write_json(self.next_draft_path("task"), draft)
        args = ["create", "--file", str(path), "--dedup-mode", "off"]
        if ready:
            args.append("--ready")
        body = self.assert_ok(self.cli("validate_task.py", *args, agent=agent),
                              "validate_task")
        task_id = helpers.find_first_key(body, "task_id")
        self.assertIsNotNone(task_id, msg="create did not return a task_id")
        return task_id

    def claim(self, task_id, lease=None, agent=None):
        args = ["claim", "--task", task_id]
        if lease is not None:
            args += ["--lease", str(lease)]
        return self.cli("claim_task.py", *args, agent=agent)

    def claim_ok(self, task_id, lease=None, agent=None):
        return self.assert_ok(self.claim(task_id, lease=lease, agent=agent),
                              "claim_task")

    def submit_delivery(self, task_id, agent=None):
        artifact = self.project_dir() / "artifacts" / "report.md"
        helpers.write_text_file(artifact, "completion gate artifact\n")
        digest, size = helpers.sha256_of(artifact)
        draft = {
            "summary": "Delivered artifacts/report.md for the completion gate.",
            "artifacts": [{"path": "artifacts/report.md", "sha256": digest,
                           "bytes": size}],
            "tests": [],
            "acceptance": [{
                "criterion": self.DEFAULT_TASK["acceptance_criteria"][0],
                "passed": True,
                "evidence": "artifacts/report.md#L1",
            }],
            "known_limits": [],
            "follow_ups": [],
        }
        path = self.write_json(self.next_draft_path("delivery"), draft)
        return self.cli("validate_delivery.py", "submit", "--task", task_id,
                        "--file", str(path), agent=agent)

    def transition(self, task_id, to, agent=None, **extra):
        args = ["transition", "--task", task_id, "--to", to, "--reason", "test"]
        for key, value in extra.items():
            args += ["--%s" % key.replace("_", "-"), str(value)]
        return self.cli("validate_task.py", *args, agent=agent)

    # -- project status / completion -------------------------------------------------

    def update_status(self, status, *, reason="v1.2 completion test", force=False,
                      expect_failure=False, agent=None):
        args = ["update", "--status", status, "--reason", reason]
        if force:
            args.append("--force")
        result = self.cli("discover_project.py", *args, agent=agent)
        if expect_failure:
            return result
        return self.assert_ok(result, "discover_project")

    def complete(self, *, force=False, agent=None):
        return self.update_status("completed", reason="board is empty", force=force,
                                  agent=agent)

    def read_project(self):
        return helpers.read_project(self.home, self.project)

    def status(self, agent=None):
        return self.cli("swarm.py", "status", agent=agent)

    def status_row(self, agent=None):
        body = self.assert_ok(self.status(agent), "swarm")
        for row in body["data"]["projects"]:
            if row["project_id"] == self.project:
                return body, row
        self.fail("status did not include project %s" % self.project)

    def project_completed_events(self):
        return [event for event in helpers.read_events(self.project_dir())
                if event.get("type") == "project.completed"]

    # -- session guard ---------------------------------------------------------------

    def session_guard(self, *, assert_safe=False, agent=None):
        args = ["session-guard"]
        if assert_safe:
            args.append("--assert")
        return self.cli("swarm.py", *args, agent=agent)

    # ==================================================================================
    # completion gate
    # ==================================================================================

    def test_completion_gate_rejects_open_task(self):
        task_id = self.create_task(ready=True)
        before = self.read_project()
        body = self.assert_failure(
            self.update_status("completed", expect_failure=True),
            code="PROJECT_NOT_COMPLETE", exit_code=helpers.EXIT_USAGE,
            note="a ready task is open work: completion must be refused")
        details = body["error"]["details"]
        self.assertEqual(details["counts"]["open_tasks"], 1)
        self.assertEqual(details["counts"]["live_claims"], 0)
        kinds = {item["kind"] for item in details["blockers"]}
        self.assertIn("open_task", kinds)
        self.assertEqual(details["categories"]["open_tasks"][0]["task_id"], task_id)
        self.assertEqual(self.read_project()["status"], "active",
                         msg="a refused completion must not change PROJECT.json")
        self.assertEqual(self.read_project()["version"], before["version"],
                         msg="a refused completion must not bump the project version")
        self.assertEqual(self.project_completed_events(), [],
                         msg="a refused completion must not emit project.completed")

    def test_completion_gate_rejects_live_claim(self):
        task_id = self.create_task(ready=True)
        self.claim_ok(task_id, lease=600)
        body = self.assert_failure(
            self.update_status("completed", expect_failure=True),
            code="PROJECT_NOT_COMPLETE", exit_code=helpers.EXIT_USAGE)
        details = body["error"]["details"]
        self.assertEqual(details["counts"]["live_claims"], 1)
        live = details["categories"]["live_claims"]
        self.assertEqual(live[0]["task_id"], task_id)
        self.assertEqual(live[0]["agent_id"], self.AGENT)
        self.assertIn("live_claim",
                      {item["kind"] for item in details["blockers"]})

    def test_completion_gate_rejects_pending_delivery(self):
        task_id = self.create_task(ready=True)
        self.claim_ok(task_id, lease=600)
        self.assert_ok(self.submit_delivery(task_id), "validate_delivery")
        body = self.assert_failure(
            self.update_status("completed", expect_failure=True),
            code="PROJECT_NOT_COMPLETE", exit_code=helpers.EXIT_USAGE)
        details = body["error"]["details"]
        self.assertEqual(details["counts"]["pending_deliveries"], 1)
        pending = details["categories"]["pending_deliveries"]
        self.assertEqual(pending[0]["task_id"], task_id)
        self.assertIn("pending_delivery",
                      {item["kind"] for item in details["blockers"]})

    def test_empty_project_can_still_be_completed(self):
        # CONTRACT path kept intact: test_acceptance.py:455 (empty project).
        body = self.complete()
        self.assertEqual(body["data"]["project"]["status"], "completed")
        self.assertIs(body["data"]["forced"], False)
        events = self.project_completed_events()
        self.assertEqual(len(events), 1)
        self.assertIsNone(events[0]["details"].get("forced"),
                          msg="an unforced completion must not be marked forced")

    def test_force_completes_and_marks_forced(self):
        task_id = self.create_task()  # proposed, still open
        body = self.update_status("completed", reason="forced for the test",
                                  force=True)
        self.assertEqual(body["data"]["project"]["status"], "completed")
        self.assertIs(body["data"]["forced"], True)
        events = self.project_completed_events()
        self.assertEqual(len(events), 1)
        details = events[0]["details"]
        self.assertIs(details.get("forced"), True)
        self.assertEqual(details.get("blocker_counts", {}).get("open_tasks"), 1)
        self.assertTrue(details.get("blockers"),
                        msg="forced completion records the blockers it bypassed")
        self.assertIn(task_id, json.dumps(details.get("blockers")))

    def test_force_still_requires_a_reason(self):
        self.create_task()
        result = self.cli("discover_project.py", "update", "--status", "completed",
                          "--force")
        self.assert_failure(result, code="USAGE", exit_code=helpers.EXIT_USAGE,
                            note="--force does not replace --reason")

    # ==================================================================================
    # completed projects are read-only
    # ==================================================================================

    def test_completed_project_rejects_writes_but_allows_release_and_status(self):
        claimed = self.create_task(ready=True, title="Claimed task before completion")
        untouched = self.create_task(ready=True, title="Second task before completion")
        self.claim_ok(claimed, lease=600)
        self.update_status("completed", reason="forced with a live claim", force=True)
        self.assertEqual(self.read_project()["status"], "completed")

        # task creation / update / transition are refused
        created = self.cli("validate_task.py", "create", "--file",
                           str(self.write_json(self.next_draft_path("task"),
                                               self.DEFAULT_TASK)),
                           "--dedup-mode", "off")
        self.assert_failure(created, code="PROJECT_COMPLETED",
                            exit_code=helpers.EXIT_NOT_FOUND)
        task_doc = helpers.read_task(self.home, self.project, untouched)
        patch = self.write_json(self.next_draft_path("patch"),
                                {"title": "renamed after completion"})
        updated = self.cli("validate_task.py", "update", "--task", untouched,
                           "--file", str(patch),
                           "--expect-version", str(task_doc["version"]))
        self.assert_failure(updated, code="PROJECT_COMPLETED",
                            exit_code=helpers.EXIT_NOT_FOUND)
        moved = self.transition(untouched, "blocked")
        self.assert_failure(moved, code="PROJECT_COMPLETED",
                            exit_code=helpers.EXIT_NOT_FOUND)

        # claims are refused (claim/renew/start), but release still works
        taken = self.claim(untouched)
        self.assert_failure(taken, code="PROJECT_COMPLETED",
                            exit_code=helpers.EXIT_NOT_FOUND)
        renewed = self.cli("claim_task.py", "renew", "--task", claimed)
        self.assert_failure(renewed, code="PROJECT_COMPLETED",
                            exit_code=helpers.EXIT_NOT_FOUND)
        started = self.cli("claim_task.py", "start", "--task", claimed)
        self.assert_failure(started, code="PROJECT_COMPLETED",
                            exit_code=helpers.EXIT_NOT_FOUND)
        takeover = self.cli("claim_task.py", "takeover", "--task", claimed,
                            "--reason", "recovery")
        self.assert_failure(takeover, code="PROJECT_COMPLETED",
                            exit_code=helpers.EXIT_NOT_FOUND)

        # deliveries are refused
        submitted = self.submit_delivery(claimed)
        self.assert_failure(submitted, code="PROJECT_COMPLETED",
                            exit_code=helpers.EXIT_NOT_FOUND)
        verified = self.cli("validate_delivery.py", "verify", "--task", claimed,
                            "--by", self.AGENT)
        self.assert_failure(verified, code="PROJECT_COMPLETED",
                            exit_code=helpers.EXIT_NOT_FOUND)
        rejected = self.cli("validate_delivery.py", "reject", "--task", claimed,
                            "--reason", "too late")
        self.assert_failure(rejected, code="PROJECT_COMPLETED",
                            exit_code=helpers.EXIT_NOT_FOUND)

        # read-only + release stay allowed
        listed = self.assert_ok(self.cli("validate_task.py", "list"), "validate_task")
        self.assertTrue(listed["data"]["tasks"])
        task_status = self.assert_ok(self.cli("claim_task.py", "status", "--task",
                                              claimed), "claim_task")
        self.assertEqual(task_status["data"]["holder"], self.AGENT)
        released = self.assert_ok(self.cli("claim_task.py", "release", "--task",
                                           claimed, "--reason",
                                           "releasing after project completion"),
                                  "claim_task")
        self.assertEqual(released["data"]["to"], "ready")
        self.assertEqual(helpers.read_task(self.home, self.project,
                                           claimed).get("status"), "ready")

    def test_reopen_with_active_allows_new_work(self):
        self.complete()
        rejected = self.cli("validate_task.py", "create", "--file",
                           str(self.write_json(self.next_draft_path("task"),
                                               self.DEFAULT_TASK)),
                           "--dedup-mode", "off")
        self.assert_failure(rejected, code="PROJECT_COMPLETED",
                            exit_code=helpers.EXIT_NOT_FOUND)
        reopened = self.update_status("active", reason="the user asked for more work")
        self.assertEqual(reopened["data"]["project"]["status"], "active")
        task_id = self.create_task(ready=True)
        self.assertRegex(task_id, helpers.TASK_ID_RE)

    # ==================================================================================
    # enter on a completed project
    # ==================================================================================

    def test_enter_completed_short_circuits_without_claiming(self):
        task_id = self.create_task(ready=True)
        self.update_status("completed", reason="forced for the enter test", force=True)
        tasks_before = len(helpers.live_claim_files(self.home, self.project))
        body = self.assert_ok(
            self.cli("swarm.py", "enter", "--goal-text", self.GOAL, "--claim",
                     "--capabilities", ALL_CAPS, project=False),
            "swarm")
        data = body["data"]
        self.assertEqual(data["action"], "completed")
        self.assertEqual(data["wait_status"], "project_completed")
        self.assertIs(data["needs_plan"], False)
        self.assertEqual(data["candidates"], [])
        self.assertIsNone(data["claimed"])
        self.assertEqual(data["project_status"], "completed")
        self.assertEqual(data["nudge"]["kind"], "completed")
        self.assertIn("项目已完成", data["nudge"]["text"])
        # compatibility fields clients already parse
        for key in ("deadline", "board", "peers", "completion", "stalled",
                    "orphaned_claims", "goal", "planning", "pick"):
            self.assertIn(key, data)
        self.assertEqual(data["board"]["tasks"], 1)
        self.assertEqual(data["board"]["live_claims"], 0)
        self.assertEqual(len(helpers.live_claim_files(self.home, self.project)),
                         tasks_before, msg="enter must not claim on a completed project")
        self.assertEqual(helpers.read_task(self.home, self.project, task_id)
                         .get("claim"), None)
        self.assertEqual(len(list((self.project_dir() / "board" / "tasks")
                                  .glob("*.json"))),
                         1, msg="enter must not create tasks on a completed project")

    def test_enter_active_exposes_completion_and_liveness_fields(self):
        self.create_task(ready=True)
        body = self.assert_ok(
            self.cli("swarm.py", "enter", "--goal-text", self.GOAL, project=False),
            "swarm")
        data = body["data"]
        self.assertNotEqual(data["action"], "completed")
        self.assertEqual(data["project_status"], "active")
        self.assertIs(data["completion"]["ready"], False)
        self.assertEqual(data["completion"]["counts"]["open_tasks"], 1)
        self.assertIn("stalled", data)
        self.assertEqual(data["orphaned_claims"], [])

    # ==================================================================================
    # session guard
    # ==================================================================================

    def test_session_guard_assert_blocks_active_with_live_claim(self):
        task_id = self.create_task(ready=True)
        self.claim_ok(task_id, lease=600)
        body = self.assert_failure(
            self.session_guard(assert_safe=True), code="SESSION_NOT_SAFE",
            exit_code=helpers.EXIT_POLICY,
            note="an active project with a live claim must keep the client alive")
        details = body["error"]["details"]
        self.assertIs(details["may_end"], False)
        self.assertEqual(details["project_status"], "active")
        mine = details["my_live_claims"]
        self.assertEqual([item["task_id"] for item in mine], [task_id])
        self.assertIs(mine[0]["expired"], False)
        self.assertGreaterEqual(details["open_tasks"]["count"], 1)
        self.assertIn(task_id, details["open_tasks"]["ids"])
        self.assertIn("completion", details)
        self.assertIs(details["completion"]["ready"], False)
        self.assertTrue(details["next_actions"],
                        msg="session guard must emit actionable Chinese next steps")
        self.assertIn("活认领", "；".join(details["next_actions"]))

    def test_session_guard_assert_blocks_open_tasks_without_claim(self):
        task_id = self.create_task(ready=True)
        body = self.assert_failure(
            self.session_guard(assert_safe=True), code="SESSION_NOT_SAFE",
            exit_code=helpers.EXIT_POLICY,
            note="open tasks alone must keep the client alive")
        details = body["error"]["details"]
        self.assertIs(details["may_end"], False)
        self.assertEqual(details["my_live_claims"], [])
        self.assertEqual(details["open_tasks"]["ids"], [task_id])
        self.assertIn("项目未完成",
                      "；".join(details["next_actions"]))

    def test_session_guard_plain_mode_reports_but_exits_zero(self):
        task_id = self.create_task(ready=True)
        body = self.assert_ok(self.session_guard(), "swarm")
        data = body["data"]
        self.assertIs(data["may_end"], False)
        self.assertEqual(data["ready_tasks"], [task_id])
        self.assertIn("notice", data)
        self.assertIsInstance(data["notice"], str)
        self.assertTrue(data["notice"])

    def test_session_guard_allows_completed_project(self):
        self.complete()
        body = self.assert_ok(self.session_guard(assert_safe=True), "swarm")
        data = body["data"]
        self.assertIs(data["may_end"], True)
        self.assertEqual(data["project_status"], "completed")
        self.assertEqual(data["next_actions"], ["项目已完成：结束并报告"])

    def test_session_guard_requires_project_or_agent_flags(self):
        # ``--assert`` in a project-less run is a usage error, not a crash.
        result = self.cli("swarm.py", "session-guard", "--assert", project=False)
        self.assert_failure(result, code="USAGE", exit_code=helpers.EXIT_USAGE)

    # ==================================================================================
    # swarm.py status: stalled / orphaned_claims / completion
    # ==================================================================================

    def test_status_reports_stalled_and_orphaned_when_client_stopped(self):
        task_id = self.create_task(ready=True)
        self.claim_ok(task_id, lease=600)
        body, row = self.status_row()
        self.assertIs(row["stalled"], False,
                      msg="a fresh claim by a fresh agent is not stalled")
        self.assertEqual(row["orphaned_claims"], [])
        self.assertIs(row["completion"]["ready"], False)
        self.assertNotIn(self.project, body["data"]["stalled_projects"])
        # Simulate the real defect: the DSH client stopped mid-task; its claim
        # expired and its last_seen went stale.
        claim = helpers.read_live_claim(self.home, self.project, task_id)
        claim["lease_until"] = helpers.ts_seconds_ago(3600)
        helpers.write_json_file(
            self.project_dir() / "board" / "claims" / ("%s.json" % task_id),
            claim)
        agent_path = self.project_dir() / "agents" / ("%s.json" % self.AGENT)
        agent_doc = helpers.read_json_file(agent_path)
        agent_doc["last_seen"] = helpers.ts_days_ago(30)
        helpers.write_json_file(agent_path, agent_doc)

        body, row = self.status_row()
        self.assertIs(row["stalled"], True,
                      msg="open work + no fresh agent must be reported as stalled")
        self.assertEqual([item["task_id"] for item in row["orphaned_claims"]],
                         [task_id])
        self.assertEqual(row["orphaned_claims"][0]["agent_id"], self.AGENT)
        self.assertIn(self.project, body["data"]["stalled_projects"])

        # session-guard surfaces the same recovery hint
        guard = self.assert_ok(self.session_guard(), "swarm")
        self.assertEqual([item["task_id"] for item in
                          guard["data"]["orphaned_claims"]], [task_id])
        self.assertIn(task_id, guard["data"]["takeover_ready"])

    def test_status_reports_completion_ready_and_orphaned_in_list(self):
        task_id = self.create_task(ready=True)  # unclaimed -> no orphaned claim
        body, row = self.status_row()
        self.assertEqual(row["orphaned_claims"], [])
        self.assertIs(row["stalled"], False)
        self.assertIs(row["completion"]["ready"], False)
        self.assertEqual(row["completion"]["counts"]["open_tasks"], 1)
        self.assertNotIn(self.project, body["data"]["completion_ready_projects"])
        self.assert_ok(self.transition(task_id, "cancelled"), "validate_task")
        self.complete()
        body, row = self.status_row()
        self.assertEqual(row["status"], "completed")
        self.assertIs(row["completion"]["ready"], True)
        self.assertIn(self.project, body["data"]["completion_ready_projects"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
