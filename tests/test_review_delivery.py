"""Review fixes for the delivery layer: F3 (claim/terminal write order),
F8 (evidence gate anchors) and F11 (verification is not a rubber stamp).

* F3 — ``verify`` used to archive/delete the claim *before* writing the completed
  task. A failed task write then left a dead claim and a leaked capacity slot.
  The terminal task is now written first; the claim is retired only after the
  completed task exists, and a failed write keeps the claim alive for a retry.
* F8 — a bare ``/`` was an anchor, ``TODO/待办``/``probably fine``/``感觉没问题``
  and a failing ``exit_code=1`` could pass, while honest evidence that mentions a
  *resolved* earlier weakness ("previously unverified ... now covered") was
  rejected. All four directions are covered here.
* F11 — a test result needs a reproducible command (and a real ``result_path`` when
  one is cited), and low/medium-risk work can no longer be produced and verified
  end-to-end by the same agent without ``--allow-self-verify``.

CLI-level, one temp home per test; the F3 failure injection holds the real parent
task lock and removes the task file while ``verify`` waits on it.

Run from the skill root::

    python -m unittest discover -s tests -p "test_review_delivery.py" -v
"""
from __future__ import annotations

import copy
import sys
import time
import unittest
from pathlib import Path

try:
    import helpers
except ImportError:  # pragma: no cover
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import helpers


ALL_CAPS = "research,design,implementation,testing,integration,verification,documentation,operations"


class ReviewDeliveryTestCase(helpers.SwarmTestCase):
    PROJECT_NAME = "Review Delivery Project"
    GOAL = "Deliver a project whose deliveries are gated by evidence, not claims."
    OTHER_AGENT = "A-test-02"
    DEFAULT_TASK = {
        "title": "Deliver the evidence artifact",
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
        self.lib = helpers.require_swarmlib()
        self.task = None
        self.assert_ok(self.cli("init_swarm.py", "init", project=False), "init_swarm")
        body = self.assert_ok(
            self.cli("discover_project.py", "create", "--name", self.PROJECT_NAME,
                     "--goal-statement", self.GOAL, project=False),
            "discover_project")
        self.project = helpers.find_first_key(body, "project_id")
        self.assertIsNotNone(self.project, msg="create did not return a project_id")
        for agent in (self.AGENT, self.OTHER_AGENT):
            self.assert_ok(
                self.cli("discover_project.py", "join", "--capabilities", ALL_CAPS,
                         "--name", "delivery agent %s" % agent, agent=agent),
                "discover_project")

    # -- helpers ---------------------------------------------------------------------

    def project_dir(self):
        return helpers.project_dir(self.home, self.project)

    def task_doc(self, task_id):
        return helpers.read_task(self.home, self.project, task_id)

    def create_task(self, *, ready=False):
        draft = copy.deepcopy(self.DEFAULT_TASK)
        path = self.write_json(self.next_draft_path("task"), draft)
        args = ["create", "--file", str(path), "--dedup-mode", "off"]
        if ready:
            args.append("--ready")
        body = self.assert_ok(self.cli("validate_task.py", *args), "validate_task")
        return body["data"]["task"]["task_id"]

    def claim(self, task_id, *, lease=None):
        args = ["claim", "--task", task_id]
        if lease is not None:
            args += ["--lease", str(lease)]
        return self.assert_ok(self.cli("claim_task.py", *args), "claim_task")

    def start(self, task_id):
        return self.assert_ok(self.cli("claim_task.py", "start", "--task", task_id),
                              "claim_task")

    def write_artifact(self):
        path = self.project_dir() / "artifacts" / "report.md"
        helpers.write_text_file(path, "review delivery artifact\n")
        return helpers.sha256_of(path)

    def delivery_draft(self, evidence="artifacts/report.md#L1",
                       tests=None, acceptance=None):
        self.assertIsNotNone(self.task, msg="test bug: create a task first")
        digest, size = self.write_artifact()
        if tests is None:
            tests = [{"command": "python -m unittest",
                      "exit_code": 0, "result_path": None}]
        if acceptance is None:
            acceptance = [{
                "criterion": self.DEFAULT_TASK["acceptance_criteria"][0],
                "passed": True,
                "evidence": evidence,
            }]
        return {
            "project_id": self.project,
            "task_id": self.task,
            "agent_id": self.AGENT,
            "summary": "Delivered artifacts/report.md for the review-delivery test.",
            "artifacts": [{"path": "artifacts/report.md", "sha256": digest,
                           "bytes": size}],
            "tests": tests,
            "acceptance": acceptance,
            "known_limits": [],
            "follow_ups": [],
        }

    def check_draft(self, draft):
        path = self.write_json(self.next_draft_path("delivery"), draft)
        return self.cli("validate_delivery.py", "check", "--file", str(path))

    def submit(self, draft_path, *, agent=None):
        return self.cli("validate_delivery.py", "submit", "--task", self.task,
                        "--file", str(draft_path), agent=agent)

    def submit_ok(self, draft=None, *, agent=None):
        draft = draft or self.delivery_draft()
        path = self.write_json(self.next_draft_path("delivery"), draft)
        body = self.assert_ok(self.submit(path, agent=agent), "validate_delivery")
        return body["data"]["delivery"]["delivery_id"]

    def verify(self, task_id=None, *, by=None, delivery=None, extra=(), agent=None):
        args = ["verify"]
        if delivery is not None:
            args += ["--delivery", delivery]
        else:
            args += ["--task", task_id or self.task]
        if by is not None:
            args += ["--by", by]
        args += list(extra)
        return self.cli("validate_delivery.py", *args, agent=agent)

    def submitted_task_in_review(self):
        self.task = self.create_task(ready=True)
        self.claim(self.task, lease=600)
        self.start(self.task)
        delivery_id = self.submit_ok()
        return self.task, delivery_id

    # ==================================================================================
    # F3 — claim retirement happens only after the terminal task write
    # ==================================================================================

    def test_submit_hands_off_claim_and_verify_completes_without_it(self):
        task_id, delivery_id = self.submitted_task_in_review()
        # v1.11 handoff: finishing your part releases the claim immediately so
        # the verifier (another client) never waits for a dead 30-minute lease.
        self.assertEqual(helpers.live_claim_files(self.home, self.project), [],
                         msg="submit must hand the task off, not hold a claim")
        history = helpers.claim_history_files(self.home, self.project)
        self.assertEqual(len(history), 1)
        self.assertEqual(helpers.read_json_file(history[0]).get("status"),
                         "handoff_to_review")
        agent = helpers.read_json_file(self.project_dir() / "agents"
                                       / ("%s.json" % self.AGENT))
        self.assertEqual(agent.get("current_tasks"), [],
                         msg="the submitter's capacity slot must be freed")
        body = self.assert_ok(self.verify(task_id=task_id, by=self.OTHER_AGENT),
                              "validate_delivery")
        self.assertEqual(body["data"]["task_status"], "completed")
        self.assertEqual(helpers.live_claim_files(self.home, self.project), [],
                         msg="a completed task must not keep a live claim")
        self.assertEqual(
            helpers.read_delivery(self.home, self.project, delivery_id).get("status"),
            "verified")

    def test_verify_failure_after_terminal_write_leaks_no_claim(self):
        task_id, delivery_id = self.submitted_task_in_review()
        task_path = self.project_dir() / "board" / "tasks" / ("%s.json" % task_id)
        pdir = self.project_dir()
        # Hold the parent task lock: verify writes the verified delivery and then
        # blocks; removing the task file injects a failure *after* the delivery
        # write. A failed verify must not conjure a claim that nobody holds.
        with self.lib.lock(pdir, "task-%s" % task_id, timeout=30,
                           stale_seconds=120):
            proc, argv = self.popen("validate_delivery.py", "verify", "--task",
                                    task_id, "--by", self.OTHER_AGENT)
            time.sleep(1.5)
            task_path.unlink()
        result = self.finish(proc, argv)
        self.assertNotEqual(result.returncode, 0,
                            msg="the injected terminal-write failure must surface")
        self.assertEqual(helpers.live_claim_files(self.home, self.project), [],
                         msg="a failed verify must not leak or create a claim")
        history = helpers.claim_history_files(self.home, self.project)
        self.assertEqual(len(history), 1)
        self.assertEqual(helpers.read_json_file(history[0]).get("status"),
                         "handoff_to_review")
        agent = helpers.read_json_file(self.project_dir() / "agents"
                                       / ("%s.json" % self.AGENT))
        self.assertNotIn(task_id, agent.get("current_tasks") or [],
                         msg="the capacity slot stays free: work was handed off")
        # The delivery was rolled back so a retry is possible.
        self.assertEqual(
            helpers.read_delivery(self.home, self.project, delivery_id).get("status"),
            "submitted",
            msg="F3: a failed verify must roll the delivery back to submitted")
        self.assertIsNone(
            helpers.read_delivery(self.home, self.project,
                                  delivery_id).get("verified_by"))

    # ==================================================================================
    # F8 — evidence gate: no bare "/", no review-shaped non-answers
    # ==================================================================================

    def test_evidence_gate_rejects_weak_or_unanchored_forms(self):
        self.task = self.create_task(ready=True)
        bad = (
            "pending review of tests/out.txt",
            "TODO/待办",
            "probably fine; ran pytest",
            "感觉没问题 tests/out.txt",
            "ran pytest, exit_code=1",
            "see / for details",
            "should work",
        )
        for evidence in bad:
            with self.subTest(evidence=evidence):
                result = self.check_draft(self.delivery_draft(evidence=evidence))
                self.assert_failure(
                    result, code="EVIDENCE_INVALID",
                    exit_code=helpers.EXIT_USAGE,
                    note="F8: %r must not pass the evidence gate" % evidence)
                self.assertIn("evidence",
                              result.stdout_bytes.decode("utf-8", "replace").lower())

    def test_evidence_gate_accepts_concrete_and_resolved_evidence(self):
        self.task = self.create_task(ready=True)
        good = (
            "artifacts/验收.md 复核通过",
            "python -m unittest discover -s tests (exit_code=0)",
            "sha256:0123456789abcdef",
            "tests/out.txt: 12 tests passed",
            "previously unverified branch, now covered by tests/out.txt",
        )
        for evidence in good:
            with self.subTest(evidence=evidence):
                body = self.assert_ok(
                    self.check_draft(self.delivery_draft(evidence=evidence)),
                    "validate_delivery",
                    note="F8: %r should be concrete evidence" % evidence)
                self.assertIs(body["data"]["valid"], True)

    # ==================================================================================
    # F11 — verification requires reproducible tests and an independent verifier
    # ==================================================================================

    def test_test_record_without_command_is_rejected(self):
        self.task = self.create_task(ready=True)
        draft = self.delivery_draft(
            tests=[{"command": "", "exit_code": 0, "result_path": None}])
        checked = self.check_draft(draft)
        self.assert_failure(checked, exit_code=helpers.EXIT_USAGE,
                            note="F11: an unevidenced test record must fail the checks")
        self.assertIn("command", checked.stdout_bytes.decode("utf-8", "replace"))

    def test_verify_rejects_test_record_without_command(self):
        self.submitted_task_in_review()
        # Legit delivery first, then swap in a test record with no command so the
        # tampering is caught at verify time (submit itself only records checks).
        delivery_files = sorted((self.project_dir() / "delivery").glob("DL-*.json"))
        self.assertEqual(len(delivery_files), 1)
        doc = helpers.read_json_file(delivery_files[0])
        doc["tests"] = [{"command": "", "exit_code": 0, "result_path": None}]
        helpers.write_json_file(delivery_files[0], doc)
        result = self.verify(task_id=self.task, by=self.OTHER_AGENT)
        self.assert_failure(result, code="ACCEPTANCE_UNMET",
                            exit_codes=(helpers.EXIT_USAGE,),
                            note="F11: verify must reject an unrecorded test run")
        self.assertIn("command", result.stdout_bytes.decode("utf-8", "replace"))

    def test_low_risk_self_verify_requires_explicit_flag(self):
        task_id, delivery_id = self.submitted_task_in_review()
        refused = self.verify(task_id=task_id, by=self.AGENT)
        self.assert_failure(
            refused, code="PERMISSION_DENIED", exit_code=helpers.EXIT_POLICY,
            note="F11: low/medium risk may not be produced and verified by one agent")
        self.assertEqual(self.task_doc(task_id).get("status"), "review",
                         msg="a refused self-verify must not move the task")
        self.assertEqual(
            helpers.read_delivery(self.home, self.project, delivery_id).get("status"),
            "submitted")
        allowed = self.verify(task_id=task_id, by=self.AGENT,
                              extra=["--allow-self-verify"])
        body = self.assert_ok(allowed, "validate_delivery")
        self.assertEqual(body["data"]["task_status"], "completed")
        events = helpers.read_events(self.project_dir())
        verified = [event for event in events
                    if event.get("type") == "delivery.verified"]
        self.assertEqual(len(verified), 1)
        self.assertIs((verified[0].get("details") or {}).get("allow_self_verify"),
                      True,
                      msg="F11: the self-verify bypass must be audited")


if __name__ == "__main__":  # pragma: no cover
    unittest.main(verbosity=2)
