"""Review-fix regression suite: state machine, delivery and approval invariants.

Covers the P1 findings of the 2026-11-02 independent reviews that live in the
task/delivery/approval CLIs:

* F-03 — the project completion gate / read-only check was pre-checked outside
  the project lock, so ``update --status completed`` could commit between the
  check and the write (`create`, `claim`, `split`, delivery mutations). Every
  mutating write now re-reads PROJECT.json under the lock it writes with.
* F1-D — ``validate_delivery.py verify/reject/submit`` re-read the documents
  inside the locks but did not re-check their status, so a concurrent
  verify/reject could flip ``verified -> rejected`` or ``completed ->
  in_progress``; ``submit``'s rollback could delete a delivery a completed task
  already referenced.
* F2-D — the documented v1.5 gate-claim flow (claim -> ask -> answer on a
  ``needs_approval`` task) produced ``CLAIM_INCONSISTENT`` / ``ORPHAN_CLAIM``
  from the project's own lint.
* F5 / F6 / F9 / F10 — split must not dissolve the high-risk approval gate,
  update must not lower risk_level to bypass it while another agent holds the
  claim, ``--by``/``--relay`` must not impersonate users or agents, and reject
  must release the gate claim instead of leaking a capacity slot.

CLI-level, one temp home per test, plus deterministic process interleavings:
the test holds the real project lock, starts the CLI (which passes its
out-of-lock pre-check and blocks on the lock), mutates the state while holding
the lock, then releases it.

Run from the skill root::

    python -m unittest discover -s tests -p "test_review_state.py" -v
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


class ReviewStateTestCase(helpers.SwarmTestCase):
    """Shared temp home, one project, two registered agents."""

    PROJECT_NAME = "Review State Project"
    GOAL = "Deliver a project whose state machine survives review regressions."
    OTHER_AGENT = "A-test-02"
    DEFAULT_TASK = {
        "title": "Deliver the review-state artifact",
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
    GATE_TASK = {
        "title": "Publish the reviewed release notes",
        "type": "operations",
        "objective": "Publish release notes only after the user approves them.",
        "inputs": [],
        "outputs": ["artifacts/notes.md"],
        "dependencies": [],
        "acceptance_criteria": ["artifacts/notes.md exists and matches the approved text"],
        "required_capabilities": ["operations"],
        "estimated_cost": 2,
        "priority": 50,
        "benefit": 60,
        "risk_level": "high",
    }

    def setUp(self):
        super().setUp()
        self.lib = helpers.require_swarmlib()
        self.assert_ok(self.cli("init_swarm.py", "init", project=False), "init_swarm")
        self.project = self.create_project()
        for agent in (self.AGENT, self.OTHER_AGENT):
            self.assert_ok(
                self.cli("discover_project.py", "join", "--capabilities", ALL_CAPS,
                         "--name", "review agent %s" % agent, agent=agent),
                "discover_project")

    # -- setup / inspection helpers --------------------------------------------------

    def create_project(self):
        body = self.assert_ok(
            self.cli("discover_project.py", "create", "--name", self.PROJECT_NAME,
                     "--goal-statement", self.GOAL, project=False),
            "discover_project")
        project_id = helpers.find_first_key(body, "project_id")
        self.assertIsNotNone(project_id, msg="create did not return a project_id")
        return project_id

    def project_dir(self):
        return helpers.project_dir(self.home, self.project)

    def read_project(self):
        return helpers.read_project(self.home, self.project)

    def task_doc(self, task_id):
        return helpers.read_task(self.home, self.project, task_id)

    def create_task(self, *, ready=False, draft=None, agent=None):
        payload = copy.deepcopy(draft or self.DEFAULT_TASK)
        path = self.write_json(self.next_draft_path("task"), payload)
        args = ["create", "--file", str(path), "--dedup-mode", "off"]
        if ready:
            args.append("--ready")
        body = self.assert_ok(self.cli("validate_task.py", *args, agent=agent),
                              "validate_task")
        task_id = helpers.find_first_key(body, "task_id")
        self.assertIsNotNone(task_id, msg="create did not return a task_id")
        return task_id

    def create_gate_task(self):
        task_id = self.create_task(draft=self.GATE_TASK)
        self.assertEqual(self.task_doc(task_id).get("status"), "needs_approval",
                         msg="risk_level high must be created in needs_approval")
        return task_id

    def claim(self, task_id, agent=None, expect_ok=True):
        result = self.cli("claim_task.py", "claim", "--task", task_id, agent=agent)
        if not expect_ok:
            return result
        return self.assert_ok(result, "claim_task")

    def release(self, task_id, agent=None):
        return self.assert_ok(
            self.cli("claim_task.py", "release", "--task", task_id,
                     "--reason", "test release", agent=agent),
            "claim_task")

    def start(self, task_id):
        return self.assert_ok(
            self.cli("claim_task.py", "start", "--task", task_id), "claim_task")

    def ask(self, task_id):
        return self.assert_ok(self.cli("approval.py", "ask", "--task", task_id),
                              "approval")

    def answer(self, task_id, decision, by="user:review", relay=False, agent=None):
        args = ["answer", "--task", task_id, "--decision", decision, "--by", by]
        if relay:
            args.append("--relay")
        result = self.cli("approval.py", *args, agent=agent)
        return result

    def lint_result(self):
        return self.cli("validate_task.py", "lint")

    def assert_lint_clean(self, note=""):
        result = self.lint_result()
        body = self.assert_ok(result, "validate_task",
                              note=note or "lint must be clean")
        self.assertEqual(body["data"].get("errors"), [],
                         msg=result.describe("lint errors: %r"
                                             % (body["data"].get("errors"),)))
        return body

    def write_artifact(self):
        path = self.project_dir() / "artifacts" / "report.md"
        helpers.write_text_file(path, "review state artifact\n")
        return helpers.sha256_of(path)

    def submit_delivery(self, task_id, agent=None):
        digest, size = self.write_artifact()
        draft = {
            "summary": "Delivered artifacts/report.md for the review-state test.",
            "artifacts": [{"path": "artifacts/report.md", "sha256": digest,
                           "bytes": size}],
            "tests": [{"command": "python -m unittest",
                       "exit_code": 0, "result_path": None}],
            "acceptance": [{
                "criterion": self.DEFAULT_TASK["acceptance_criteria"][0],
                "passed": True,
                "evidence": "artifacts/report.md#L1",
            }],
            "known_limits": [],
            "follow_ups": [],
        }
        path = self.write_json(self.next_draft_path("delivery"), draft)
        return self.assert_ok(
            self.cli("validate_delivery.py", "submit", "--task", task_id,
                     "--file", str(path), agent=agent),
            "validate_delivery")

    def verify(self, task_id=None, delivery=None, by=None, extra=()):
        args = ["verify"]
        if delivery is not None:
            args += ["--delivery", delivery]
        elif task_id is not None:
            args += ["--task", task_id]
        if by is not None:
            args += ["--by", by]
        args += list(extra)
        return self.cli("validate_delivery.py", *args)

    def submitted_task_in_review(self, agent=None):
        """ready task -> claim -> start -> submit; returns (task_id, delivery_id)."""
        task_id = self.create_task(ready=True, agent=agent)
        self.claim(task_id, agent=agent)
        self.start(task_id)
        body = self.submit_delivery(task_id, agent=agent)
        return task_id, body["data"]["delivery"]["delivery_id"]

    # -- deterministic interleaving support ------------------------------------------

    def hold_project_lock(self):
        return self.lib.lock(self.project_dir(), "project", timeout=30,
                             stale_seconds=120)

    def write_project_under_lock(self, status):
        """Emulate another tool committing `update --status` under the project lock."""
        path = self.lib.project_json_path(self.project_dir())
        doc = self.lib.read_json(path)
        doc["status"] = status
        self.lib.write_json_versioned(path, doc, doc.get("version"))

    def write_delivery_under_lock(self, delivery_id, status):
        path = self.lib.delivery_path(self.project_dir(), delivery_id)
        doc = self.lib.read_json(path)
        doc["status"] = status
        self.lib.write_json_versioned(path, doc, doc.get("version"))

    # ==================================================================================
    # F2-D — gate-claim flow keeps lint clean
    # ==================================================================================

    def test_gate_claim_ask_answer_keeps_lint_clean(self):
        gate = self.create_gate_task()
        self.assert_lint_clean("lint after creating a needs_approval gate")

        # v1.5: the gate is claimed while the status stays needs_approval; this is
        # the state that used to trip CLAIM_INCONSISTENT + ORPHAN_CLAIM.
        self.claim(gate)
        claimed = self.task_doc(gate)
        self.assertEqual(claimed.get("status"), "needs_approval",
                         msg="claiming a gate must keep needs_approval")
        self.assertEqual((claimed.get("claim") or {}).get("agent_id"), self.AGENT)
        self.assert_lint_clean("lint while the approval gate is claimed")

        self.ask(gate)
        self.assert_lint_clean("lint while the approval question is pending")

        approved = self.assert_ok(self.answer(gate, "approve"), "approval")
        self.assertIs(approved["data"]["relayed"], False)
        self.assertEqual(approved["data"]["by_source"], "requester")
        ready = self.task_doc(gate)
        self.assertEqual(ready.get("status"), "ready")
        self.assertIsNone(ready.get("claim"),
                          msg="answer must clear the gate claim (F10)")
        self.assertEqual(helpers.live_claim_files(self.home, self.project), [],
                         msg="answer must archive/remove the gate claim file")
        self.assert_lint_clean("lint after the gate is approved")

        # The claimant can claim the now-ready task through the normal path.
        self.claim(gate)
        self.assertEqual(self.task_doc(gate).get("status"), "claimed")
        self.assert_lint_clean("lint after re-claiming the approved task")

    def test_gate_reject_cancels_and_lint_stays_clean(self):
        gate = self.create_gate_task()
        self.claim(gate)
        self.ask(gate)
        rejected = self.assert_ok(self.answer(gate, "reject"), "approval")
        self.assertIn("released_claims", rejected["data"])
        cancelled = self.task_doc(gate)
        self.assertEqual(cancelled.get("status"), "cancelled")
        self.assertIsNone(cancelled.get("claim"))
        self.assertEqual(helpers.live_claim_files(self.home, self.project), [],
                         msg="reject must release the gate claim (F10)")
        self.assertNotEqual(helpers.claim_history_files(self.home, self.project),
                            [], msg="the released gate claim must be archived")
        self.assert_lint_clean("lint after the gate is rejected")

    # ==================================================================================
    # F-03 — completion gate is re-checked inside the project lock
    # ==================================================================================

    def test_create_rechecks_completed_project_inside_lock(self):
        draft_path = self.write_json(self.next_draft_path("task"),
                                     self.DEFAULT_TASK)
        proc, argv = None, None
        with self.hold_project_lock():
            proc, argv = self.popen("validate_task.py", "create", "--file",
                                    str(draft_path), "--dedup-mode", "off")
            time.sleep(1.5)
            # Another tool completes the project while create waits for the lock.
            self.write_project_under_lock("completed")
        result = self.finish(proc, argv)
        body = self.assert_failure(
            result, code="PROJECT_COMPLETED",
            exit_code=helpers.EXIT_NOT_FOUND,
            note="F-03: the completion gate must be re-checked under the lock")
        self.assertEqual(body["error"]["details"].get("status"), "completed")
        self.assertEqual(sorted((self.project_dir() / "board" / "tasks").glob(
            "T-*.json")), [], msg="a refused create must not write a task")

        # Control: the same lock/wait sequence without a completion change
        # succeeds, which proves the child really reaches the write path after
        # the wait (so the failure above is the in-lock re-check, not a timeout).
        self.assert_ok(self.cli("discover_project.py", "update", "--status",
                                "active", "--reason", "control run"),
                       "discover_project")
        with self.hold_project_lock():
            proc, argv = self.popen("validate_task.py", "create", "--file",
                                    str(draft_path), "--dedup-mode", "off")
            time.sleep(1.5)
        self.assert_ok(self.finish(proc, argv), "validate_task")

    def test_claim_rechecks_completed_project_inside_lock(self):
        task_id = self.create_task(ready=True)
        with self.hold_project_lock():
            proc, argv = self.popen("claim_task.py", "claim", "--task", task_id)
            time.sleep(1.5)
            self.write_project_under_lock("completed")
        result = self.finish(proc, argv)
        self.assert_failure(
            result, code="PROJECT_COMPLETED",
            exit_code=helpers.EXIT_NOT_FOUND,
            note="F-03: a claim must re-check the completion gate under the lock")
        self.assertEqual(helpers.live_claim_files(self.home, self.project), [],
                         msg="a refused claim must not leave a live claim file")
        task = self.task_doc(task_id)
        self.assertEqual(task.get("status"), "ready")
        self.assertIsNone(task.get("claim"))

        # Control: lock/wait without the completion change claims successfully.
        self.assert_ok(self.cli("discover_project.py", "update", "--status",
                                "active", "--reason", "control run"),
                       "discover_project")
        with self.hold_project_lock():
            proc, argv = self.popen("claim_task.py", "claim", "--task", task_id)
            time.sleep(1.5)
        self.assert_ok(self.finish(proc, argv), "claim_task")

    def test_create_serialized_precheck_control(self):
        """The pre-check still fires immediately outside the lock (fast path)."""
        self.write_project_under_lock("completed")
        draft_path = self.write_json(self.next_draft_path("task"),
                                     self.DEFAULT_TASK)
        result = self.cli("validate_task.py", "create", "--file", str(draft_path),
                          "--dedup-mode", "off")
        self.assert_failure(result, code="PROJECT_COMPLETED",
                            exit_code=helpers.EXIT_NOT_FOUND)

    # ==================================================================================
    # F1-D — delivery state transitions are re-checked under the locks
    # ==================================================================================

    def test_verify_cannot_rewrite_verified_delivery(self):
        task_id, delivery_id = self.submitted_task_in_review()
        self.assert_ok(self.verify(task_id=task_id, by=self.OTHER_AGENT),
                       "validate_delivery")
        self.assertEqual(self.task_doc(task_id).get("status"), "completed")

        # A second verification of the now-verified delivery must be refused
        # instead of re-writing the terminal records (F1-D).
        again = self.verify(delivery=delivery_id, by=self.OTHER_AGENT)
        self.assert_failure(
            again, code="DELIVERY_STATE_CONFLICT",
            exit_code=helpers.EXIT_CONFLICT,
            note="F1-D: a verified delivery cannot be verified/rejected again")
        delivery = helpers.read_delivery(self.home, self.project, delivery_id)
        self.assertEqual(delivery.get("status"), "verified",
                         msg="verified must not be flipped back")
        task = self.task_doc(task_id)
        self.assertEqual(task.get("status"), "completed")
        self.assertEqual((task.get("result") or {}).get("delivery_id"), delivery_id)

    def test_failed_verification_does_not_reopen_completed_task(self):
        task_id, delivery_id = self.submitted_task_in_review()
        self.assert_ok(self.verify(task_id=task_id, by=self.OTHER_AGENT),
                       "validate_delivery")
        # Tamper the artifact so the verification checks now fail: the failure
        # path must not return the completed task to in_progress.
        (self.project_dir() / "artifacts" / "report.md").write_text(
            "tampered after completion\n", encoding="utf-8")
        failed = self.verify(delivery=delivery_id, by=self.OTHER_AGENT)
        self.assert_failure(failed, code="DELIVERY_STATE_CONFLICT",
                            exit_code=helpers.EXIT_CONFLICT)
        task = self.task_doc(task_id)
        self.assertEqual(task.get("status"), "completed",
                         msg="F1-D: completed must never be flipped to in_progress")
        self.assertEqual(
            helpers.read_delivery(self.home, self.project,
                                  delivery_id).get("status"), "verified")
        self.assertEqual(helpers.count_events(self.project_dir(),
                                              "delivery.rejected"), 0)

    def test_reject_rechecks_delivery_status_inside_lock(self):
        task_id, delivery_id = self.submitted_task_in_review()
        with self.hold_project_lock():
            proc, argv = self.popen("validate_delivery.py", "reject", "--task",
                                    task_id, "--reason", "review rejected")
            time.sleep(1.5)
            # A concurrent verifier wins while reject waits for the lock.
            self.write_delivery_under_lock(delivery_id, "verified")
        result = self.finish(proc, argv)
        self.assert_failure(
            result, code="DELIVERY_STATE_CONFLICT",
            exit_code=helpers.EXIT_CONFLICT,
            note="F1-D: reject must re-read the delivery status under the lock")
        self.assertEqual(
            helpers.read_delivery(self.home, self.project,
                                  delivery_id).get("status"), "verified",
            msg="verified must never be flipped back to rejected")
        self.assertEqual(self.task_doc(task_id).get("status"), "review",
                         msg="a refused reject must not move the task")

    def test_completed_task_is_not_reopened_by_reject(self):
        task_id, delivery_id = self.submitted_task_in_review()
        self.assert_ok(self.verify(task_id=task_id, by=self.OTHER_AGENT),
                       "validate_delivery")
        # Fabricate the crash window: a submitted delivery still exists for the
        # already-completed task. reject must refuse before writing anything.
        original = helpers.read_delivery(self.home, self.project, delivery_id)
        zombie = copy.deepcopy(original)
        zombie["delivery_id"] = "DL-900"
        zombie["status"] = "submitted"
        zombie["verified_at"] = None
        zombie["verified_by"] = None
        zombie["version"] = 1
        helpers.write_json_file(self.project_dir() / "delivery" / "DL-900.json",
                                zombie)
        result = self.cli("validate_delivery.py", "reject", "--task", task_id,
                          "--reason", "too late")
        self.assert_failure(result, code="DELIVERY_STATE_CONFLICT",
                            exit_code=helpers.EXIT_CONFLICT)
        self.assertEqual(self.task_doc(task_id).get("status"), "completed",
                         msg="completed must never be flipped to in_progress")
        self.assertEqual(
            helpers.read_delivery(self.home, self.project, "DL-900").get("status"),
            "submitted",
            msg="a refused reject must not rewrite the delivery")

    def test_submit_rollback_keeps_referenced_delivery(self):
        module = self._delivery_module()
        task_id = self.create_task(ready=True)
        task = self.task_doc(task_id)
        task["status"] = "completed"
        task["result"] = {"delivery_id": "DL-777", "verified_by": self.OTHER_AGENT,
                          "summary": "already verified", "artifacts": [],
                          "evidence": [], "tests": [], "known_limits": [],
                          "follow_ups": []}
        helpers.write_json_file(self.project_dir() / "board" / "tasks"
                                / ("%s.json" % task_id), task)
        delivery_dir = self.project_dir() / "delivery"
        helpers.write_json_file(delivery_dir / "DL-777.json",
                                {"delivery_id": "DL-777", "status": "submitted",
                                 "task_id": task_id})
        helpers.write_json_file(delivery_dir / "DL-778.json",
                                {"delivery_id": "DL-778", "status": "submitted",
                                 "task_id": task_id})
        module._discard_unreferenced_delivery(
            self.project_dir(), task_id, {"delivery_id": "DL-777"})
        self.assertTrue(
            (delivery_dir / "DL-777.json").is_file(),
            msg="F1-D: rollback must not delete a delivery the completed task "
                "references")
        module._discard_unreferenced_delivery(
            self.project_dir(), task_id, {"delivery_id": "DL-778"})
        self.assertFalse(
            (delivery_dir / "DL-778.json").is_file(),
            msg="an unreferenced submitted delivery is still rolled back")

    def _delivery_module(self):
        scripts = str(helpers.SCRIPTS_DIR)
        if scripts not in sys.path:
            sys.path.insert(0, scripts)
        import importlib
        return importlib.import_module("validate_delivery")

    # ==================================================================================
    # F5 — split cannot dissolve the high-risk approval gate
    # ==================================================================================

    def test_split_inherits_high_risk_and_re_gates_children(self):
        parent = self.create_gate_task()
        self.claim(parent)
        children = []
        for title, output in (("Render the notes", "artifacts/render.md"),
                              ("Publish the notes", "artifacts/publish.md")):
            child = copy.deepcopy(self.DEFAULT_TASK)
            child.update({
                "title": title,
                "type": "operations",
                "required_capabilities": ["operations"],
                "outputs": [output],
                "acceptance_criteria": ["%s exists and was verified" % output],
                "risk_level": "low",  # the bypass attempt
            })
            if title.startswith("Publish"):
                # And an authored "approval" must not survive the split either.
                child["approval"] = {"required": True,
                                     "approved_by": "user:anyone",
                                     "approved_at": "2026-11-02T00:00:00Z",
                                     "note": None}
            children.append(child)
        path = self.write_json(self.next_draft_path("children"), children)
        body = self.assert_ok(
            self.cli("validate_task.py", "split", "--task", parent,
                     "--file", str(path)),
            "validate_task")
        child_ids = [row["task_id"] for row in body["data"]["children"]]
        self.assertEqual(len(child_ids), 2)
        for child_id in child_ids:
            child = self.task_doc(child_id)
            self.assertEqual(child.get("risk_level"), "high",
                             msg="F5: children inherit the parent risk level")
            self.assertEqual(child.get("status"), "needs_approval",
                             msg="F5: high-risk children must wait for approval")
            self.assertEqual((child.get("approval") or {}).get("required"), True)
            self.assertIsNone(child.get("approval", {}).get("approved_by"),
                              msg="F5: approval must not be silently inherited")
            # No bypass: moving the child to ready still needs an approval.
            moved = self.cli("validate_task.py", "transition", "--task", child_id,
                             "--to", "ready", "--reason", "skip approval")
            self.assert_failure(moved, exit_code=helpers.EXIT_POLICY,
                                note="F5: the child approval gate stays enforced")
        self.assert_lint_clean("lint after splitting a high-risk task")

    def test_task_draft_cannot_assert_an_approval(self):
        draft = copy.deepcopy(self.GATE_TASK)
        draft["approval"] = {"required": True, "approved_by": "user:anyone",
                             "approved_at": "2026-11-02T00:00:00Z",
                             "note": None}
        path = self.write_json(self.next_draft_path("task"), draft)
        result = self.cli("validate_task.py", "create", "--file", str(path),
                          "--dedup-mode", "off")
        self.assert_failure(
            result, code="PERMISSION_DENIED", exit_code=helpers.EXIT_POLICY,
            note="F9: a draft must not stamp a user approval onto a high-risk task")
        self.assertEqual(sorted((self.project_dir() / "board" / "tasks").glob(
            "T-*.json")), [], msg="a rejected draft must not create a task")

    # ==================================================================================
    # F6 — update must not lower risk_level / mutate another agent's claim
    # ==================================================================================

    def test_update_cannot_lower_risk_to_bypass_approval(self):
        gate = self.create_gate_task()
        version = self.task_doc(gate)["version"]
        patch = self.write_json(self.next_draft_path("patch"),
                                {"risk_level": "low"})
        lowered = self.cli("validate_task.py", "update", "--task", gate,
                           "--file", str(patch), "--expect-version", str(version))
        self.assert_failure(lowered, code="RISK_DOWNGRADE_FORBIDDEN",
                            exit_code=helpers.EXIT_POLICY,
                            note="F6: update must not dissolve the approval gate")
        self.assertEqual(self.task_doc(gate).get("risk_level"), "high")
        self.assertEqual(self.task_doc(gate).get("status"), "needs_approval")
        # The gate is still real: ready without approval is refused.
        moved = self.cli("validate_task.py", "transition", "--task", gate,
                         "--to", "ready", "--reason", "skip approval")
        self.assert_failure(moved, exit_code=helpers.EXIT_POLICY)

    def test_update_refused_while_another_agent_holds_the_claim(self):
        task_id = self.create_task(ready=True)
        self.claim(task_id, agent=self.AGENT)
        version = self.task_doc(task_id)["version"]
        patch = self.write_json(self.next_draft_path("patch"),
                                {"priority": 70})
        result = self.cli("validate_task.py", "update", "--task", task_id,
                          "--file", str(patch), "--expect-version", str(version),
                          agent=self.OTHER_AGENT)
        self.assert_failure(result, code="PERMISSION_DENIED",
                            exit_code=helpers.EXIT_POLICY,
                            note="F6: only the live claim holder may edit a task")
        self.assertEqual(self.task_doc(task_id).get("priority"), 50)
        # The holder may still update it.
        self.assert_ok(
            self.cli("validate_task.py", "update", "--task", task_id,
                     "--file", str(patch), "--expect-version", str(version),
                     agent=self.AGENT),
            "validate_task")

    # ==================================================================================
    # F9 — --by / --relay cannot impersonate a user or go unanchored
    # ==================================================================================

    def test_answer_cannot_name_an_agent_as_the_user(self):
        gate = self.create_gate_task()
        self.claim(gate)
        self.ask(gate)
        result = self.answer(gate, "approve", by=self.OTHER_AGENT,
                             agent=self.OTHER_AGENT, relay=True)
        self.assert_failure(result, code="PERMISSION_DENIED",
                            exit_code=helpers.EXIT_POLICY,
                            note="F9: --by is the user, never a swarm agent id")
        approval = helpers.read_json_file(
            self.project_dir() / "approvals" / ("%s.json" % gate))
        self.assertEqual(approval.get("status"), "asked",
                         msg="a refused answer must not record anything")
        self.assertEqual(self.task_doc(gate).get("status"), "needs_approval")

    def test_relay_is_recorded_as_source_and_anchored_to_the_claim(self):
        gate = self.create_gate_task()
        self.claim(gate)
        self.ask(gate)
        relayed = self.assert_ok(
            self.answer(gate, "approve", by="user:review",
                        agent=self.OTHER_AGENT, relay=True),
            "approval")
        self.assertIs(relayed["data"]["relayed"], True)
        self.assertEqual(relayed["data"]["by_source"], "relay")
        self.assertIs(relayed["data"]["relay_anchored"], True)
        holders = [row["agent_id"] for row in relayed["data"]["relay_claims"]]
        self.assertEqual(holders, [self.AGENT],
                         msg="F9: the relay records the verified claim holder")
        approval = helpers.read_json_file(
            self.project_dir() / "approvals" / ("%s.json" % gate))
        self.assertEqual(approval.get("answered_by"), "user:review")
        self.assertEqual(approval.get("answered_by_agent"), self.OTHER_AGENT)
        self.assertEqual(helpers.live_claim_files(self.home, self.project), [],
                         msg="answering releases the gate claim")
        self.assert_lint_clean("lint after a relayed approval")

    def test_relay_without_a_live_claim_is_reported_as_unanchored(self):
        gate = self.create_gate_task()
        self.claim(gate)
        self.ask(gate)
        self.release(gate)
        relayed = self.assert_ok(
            self.answer(gate, "approve", by="user:review",
                        agent=self.OTHER_AGENT, relay=True),
            "approval")
        self.assertIs(relayed["data"]["relayed"], True)
        self.assertIs(relayed["data"]["relay_anchored"], False)
        self.assertEqual(relayed["data"]["relay_claims"], [])
        self.assertTrue(any("anchor" in (item.get("reason") or "")
                            for item in relayed["data"]["warnings"]),
                        msg="F9: an unanchored relay must be flagged, not hidden")
        self.assert_lint_clean("lint after an unanchored relayed approval")

    def test_legacy_approve_flag_cannot_name_an_agent(self):
        gate = self.create_gate_task()
        result = self.cli("validate_task.py", "transition", "--task", gate,
                          "--to", "ready", "--reason", "legacy approve",
                          "--approve", "--approved-by", self.OTHER_AGENT)
        self.assert_failure(result, code="PERMISSION_DENIED",
                            exit_code=helpers.EXIT_POLICY,
                            note="F9: --approved-by is a user identity")
        self.assertEqual(self.task_doc(gate).get("status"), "needs_approval")


if __name__ == "__main__":  # pragma: no cover
    unittest.main(verbosity=2)
