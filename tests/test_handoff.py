"""v1.11 handoff: finishing your part must release the claim immediately.

Real incident: a worker submitted T-006 (review), the verifier rejected the
evidence, the worker went silent but kept the 30-minute claim, so another
client's agents could neither verify nor take over and sat waiting.

Rules under test:
* ``submit`` -> task ``review``, claim released, capacity slot freed;
* a rejection -> task ``ready`` with no holder, immediately claimable again;
* a verifier never needs to hold the submitter's claim.

Run from the skill root:

    python -m unittest discover -s tests -p "test_handoff.py" -v
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

try:
    import helpers
except ImportError:  # pragma: no cover
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import helpers


class HandoffTests(helpers.SwarmTestCase):
    OTHER = "A-test-02"

    def setUp(self):
        super().setUp()
        self.project = None
        self.assert_ok(self.cli("init_swarm.py", "init", project=False), "init_swarm")
        body = self.assert_ok(
            self.cli("discover_project.py", "create", "--name", "Handoff Project",
                     "--goal-statement", "handoff on submit", project=False),
            "discover_project")
        self.project = helpers.find_first_key(body, "project_id")
        self.assertIsNotNone(self.project)
        for agent in (self.AGENT, self.OTHER):
            self.assert_ok(
                self.cli("discover_project.py", "join", "--capabilities",
                         "implementation,testing", agent=agent),
                "discover_project")
        self.task = self.create_task()

    def create_task(self):
        draft = {
            "title": "Produce one small artifact",
            "type": "implementation",
            "objective": "write artifacts/report.md",
            "inputs": [],
            "outputs": ["artifacts/report.md"],
            "dependencies": [],
            "acceptance_criteria": ["artifacts/report.md exists and was verified"],
            "required_capabilities": ["implementation"],
            "estimated_cost": 1,
            "priority": 50,
            "benefit": 50,
            "risk_level": "low",
        }
        path = self.write_json(self.next_draft_path("task"), draft)
        body = self.assert_ok(
            self.cli("validate_task.py", "create", "--file", str(path),
                     "--dedup-mode", "off", "--ready"), "validate_task")
        task = body["data"]["task"]["task_id"]
        artifact = self.project_dir() / "artifacts" / "report.md"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_text("handoff artifact\n", encoding="utf-8")
        return task

    def project_dir(self):
        return helpers.project_dir(self.home, self.project)

    def task_doc(self, task_id):
        return helpers.read_task(self.home, self.project, task_id)

    def claim(self, task_id, agent=None):
        return self.assert_ok(
            self.cli("claim_task.py", "claim", "--task", task_id,
                     agent=agent), "claim_task")

    def start(self, task_id):
        return self.assert_ok(
            self.cli("claim_task.py", "start", "--task", task_id),
            "claim_task")

    def delivery_draft(self, passed=True):
        digest, size = helpers.sha256_of(
            self.project_dir() / "artifacts" / "report.md")
        return {
            "project_id": self.project,
            "task_id": self.task,
            "agent_id": self.AGENT,
            "summary": "small artifact ready",
            "artifacts": [{"path": "artifacts/report.md", "sha256": digest,
                           "bytes": size}],
            "tests": [{"command": "python -c \"print(1)\"", "exit_code": 0,
                       "result_path": None}],
            "acceptance": [{"criterion": "artifacts/report.md exists and was verified",
                            "passed": bool(passed),
                            "evidence": "artifacts/report.md#L1"}],
            "known_limits": [],
            "follow_ups": [],
        }

    def submit(self, passed=True):
        path = self.write_json(self.next_draft_path("delivery"),
                               self.delivery_draft(passed))
        return self.cli("validate_delivery.py", "submit", "--task", self.task,
                        "--file", str(path), agent=self.AGENT)

    def claim_files(self):
        return helpers.live_claim_files(self.home, self.project)

    def test_submit_releases_the_claim_and_frees_capacity(self):
        self.claim(self.task)
        self.start(self.task)
        body = self.assert_ok(self.submit(), "validate_delivery")
        self.assertIs(body["data"]["claim_released"], True)
        self.assertEqual(self.task_doc(self.task)["status"], "review")
        self.assertIsNone(self.task_doc(self.task).get("claim"))
        self.assertEqual(self.claim_files(), [],
                         msg="submit must hand off, not hold a 30-minute lease")
        agent = helpers.read_json_file(self.project_dir() / "agents"
                                       / ("%s.json" % self.AGENT))
        self.assertEqual(agent.get("current_tasks"), [],
                         msg="capacity slot must be freed on submit")

    def test_verifier_completes_an_unclaimed_review(self):
        self.claim(self.task)
        self.start(self.task)
        self.assert_ok(self.submit(), "validate_delivery")
        verified = self.assert_ok(
            self.cli("validate_delivery.py", "verify", "--task", self.task,
                     "--by", self.OTHER, agent=self.OTHER), "validate_delivery")
        self.assertEqual(verified["data"]["task_status"], "completed")
        self.assertEqual(self.task_doc(self.task)["status"], "completed")

    def test_rejection_returns_task_to_ready_and_someone_else_can_claim(self):
        self.claim(self.task)
        self.start(self.task)
        self.assert_ok(self.submit(passed=False), "validate_delivery")
        rejected = self.cli("validate_delivery.py", "verify", "--task", self.task,
                            "--by", self.OTHER, agent=self.OTHER)
        self.assert_failure(rejected, exit_codes=(2,))
        doc = self.task_doc(self.task)
        self.assertEqual(doc["status"], "ready",
                         msg="a rejected delivery must return to the ready pool")
        self.assertIsNone(doc.get("claim"))
        self.assertEqual(self.claim_files(), [],
                         msg="rejection must not leave the old holder's claim")
        # Another client can pick it up immediately - no lease-expiry wait.
        self.claim(self.task, agent=self.OTHER)
        self.assertEqual(self.task_doc(self.task)["claim"]["agent_id"], self.OTHER)

    def test_resubmission_requires_a_fresh_claim(self):
        self.claim(self.task)
        self.start(self.task)
        self.assert_ok(self.submit(passed=False), "validate_delivery")
        self.cli("validate_delivery.py", "verify", "--task", self.task,
                 "--by", self.OTHER, agent=self.OTHER)
        without_claim = self.submit()
        self.assert_failure(without_claim, code="LEASE_LOST", exit_codes=(3,),
                            note="the author handed off; re-claim before resubmit")
        self.claim(self.task)
        self.assert_ok(self.submit(), "validate_delivery")


if __name__ == "__main__":  # pragma: no cover
    unittest.main(verbosity=2)
