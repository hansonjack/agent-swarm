"""v1.4 single-point human approval gate (``scripts/approval.py``).

Real accident this covers: in project ``P-goal-7666591eb6cf`` (P003 video)
``T-007`` (manual inspection gate) and ``T-008`` (Spreado publish approval) were
both ``needs_approval``; ZCode CLI and DSH Web each asked the user "approve
publishing to Douyin?" and WorkBuddy also reported progress, so one decision
appeared as several duplicate questions. Root cause: ``needs_approval`` had no
requester / lease / idempotency semantics and a project had no "one unanswered
question at a time" rule, so any client could open its own user prompt.

Covered contract (task-8 A-F):
  * data: ``approvals/<main task>.json`` (``approval_id = AP-<main task>``),
    strict ``schemas/approval.schema.json`` (additionalProperties: false);
  * ``ask`` is project single-point and idempotent: same task again returns the
    existing record (``deduplicated: true``, ``must_prompt_user: false``), a
    different task fails exit 3 ``APPROVAL_PENDING`` with the holder, never
    overwriting anything; only ``needs_approval`` tasks may be asked
    (exit 2 ``APPROVAL_NOT_PENDING``); ``--also`` merges one decision chain into
    a single user question;
  * ``answer`` requires the requester unless ``--relay`` is passed, is
    recorded once (a repeated answer exits 3 ``APPROVAL_ALREADY_ANSWERED`` and
    changes nothing), batch-advances ``needs_approval -> ready`` (approve) or
    ``-> cancelled`` (reject), skips tasks another client already moved (with
    warnings), and emits ``task.approved`` / ``task.rejected``;
  * ``cancel`` is requester-only, keeps the tasks ``needs_approval`` and frees
    the project's single-question slot;
  * an expired ``asked`` record is no longer a pending question: ``answer``
    refuses it (exit 3 ``APPROVAL_EXPIRED``) and ``ask`` can re-open a fresh one
    (``--ttl 0`` is immediately expired);
  * ``enter`` exposes ``approvals = {active, pending}`` and says "do not ask
    again" in ``nudge.text``; ``session-guard`` exposes ``pending_approvals`` and
    requester-aware ``next_actions``; ``status`` summarises ``pending_approvals``;
    ``doctor`` loads the approval schema/module;
  * the legacy ``transition --to ready --approve --approved-by`` path still works
    when no approval record waits for the user, and is refused with exit 2
    ``APPROVAL_PENDING`` while one does.

CLI-level, one temp home per test; nothing touches the real ``~/.agent-swarm``.

Run from the skill root::

    python -m unittest discover -s tests -p "test_approval.py" -v
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

try:
    import helpers
except ImportError:  # direct `python tests/test_approval.py`
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import helpers


ALL_CAPS = "research,design,implementation,testing,integration,verification,documentation,operations"


class ApprovalGateTestCase(helpers.SwarmTestCase):
    """One initialized temp home, one project, one registered agent per test."""

    PROJECT_NAME = "Approval Gate Project"
    GOAL = ("Deliver a project whose high-risk actions wait for exactly one "
            "human approval question at a time.")
    DEFAULT_TASK = {
        "title": "Deliver the approval-gate artifact",
        "type": "implementation",
        "objective": "Produce artifacts/report.md and cite concrete evidence.",
        "inputs": [],
        "outputs": ["artifacts/report.md"],
        "dependencies": [],
        "acceptance_criteria": ["artifacts/report.md exists and was independently verified"],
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
        self.assert_ok(
            self.cli("discover_project.py", "join", "--capabilities", ALL_CAPS,
                     "--name", "approval agent"),
            "discover_project")

    # -- setup helpers ---------------------------------------------------------------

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

    def approvals_dir(self):
        return self.project_dir() / "approvals"

    def approval_files(self):
        directory = self.approvals_dir()
        if not directory.is_dir():
            return []
        return sorted(path for path in directory.glob("*.json") if path.is_file())

    def approval_file(self, main_task):
        return self.approvals_dir() / ("%s.json" % main_task)

    def read_approval(self, main_task):
        return helpers.read_json_file(self.approval_file(main_task))

    def read_task(self, task_id):
        return helpers.read_task(self.home, self.project, task_id)

    def create_task(self, **overrides):
        title = overrides.get("title") or self.DEFAULT_TASK["title"]
        draft = json.loads(json.dumps(self.DEFAULT_TASK))
        draft.update(overrides)
        if "outputs" not in overrides:
            draft["outputs"] = ["artifacts/report.md"]
        if "objective" not in overrides:
            draft["objective"] = "Produce the verified artifact for: %s." % title
        path = self.write_json(self.next_draft_path("task"), draft)
        body = self.assert_ok(
            self.cli("validate_task.py", "create", "--file", str(path),
                     "--dedup-mode", "off"),
            "validate_task")
        task_id = body["data"]["task"]["task_id"]
        self.assertIsNotNone(task_id, msg="create did not return a task_id")
        return task_id

    def create_needs_approval_task(self, title):
        """A risk_level=high task is derived straight into needs_approval."""
        task_id = self.create_task(
            title=title, type="operations", risk_level="high",
            required_capabilities=["operations"],
            outputs=["artifacts/%s.md" % title.lower().replace(" ", "-")],
            acceptance_criteria=["%s outcome was verified by a second agent" % title])
        self.assertEqual(self.read_task(task_id).get("status"), "needs_approval",
                         msg="high-risk task must be created in needs_approval")
        # v1.5: gate tasks are claimable; the default agent owns the question.
        self.claim_ok(task_id)
        return task_id

    def claim(self, task, agent=None, client=None):
        return self.cli("claim_task.py", "claim", "--task", task,
                        agent=agent, client=client or self.CLIENT)

    def claim_ok(self, task, agent=None, client=None):
        return self.assert_ok(self.claim(task, agent=agent, client=client),
                              "claim_task")

    # -- approval CLI helpers --------------------------------------------------------

    def ask(self, task, also=None, ttl=None, summary=None, agent=None):
        args = ["ask", "--task", task]
        if also is not None:
            args += ["--also", also]
        if ttl is not None:
            args += ["--ttl", str(ttl)]
        if summary is not None:
            args += ["--summary", summary]
        return self.cli("approval.py", *args, agent=agent)

    def ask_ok(self, task, **kwargs):
        return self.assert_ok(self.ask(task, **kwargs), "approval")

    def answer(self, task, decision, by="user:test", note=None, relay=False,
               agent=None):
        args = ["answer", "--task", task, "--decision", decision, "--by", by]
        if note is not None:
            args += ["--note", note]
        if relay:
            args.append("--relay")
        return self.cli("approval.py", *args, agent=agent)

    def cancel(self, task, reason="user wants changes first", agent=None):
        return self.cli("approval.py", "cancel", "--task", task,
                        "--reason", reason, agent=agent)

    def transition(self, task, to, agent=None, **extra):
        args = ["transition", "--task", task, "--to", to, "--reason", "test"]
        for key, value in extra.items():
            flag = "--%s" % key.replace("_", "-")
            if value is True:
                args.append(flag)
            else:
                args += [flag, str(value)]
        return self.cli("validate_task.py", *args, agent=agent)

    def status(self):
        return self.assert_ok(self.cli("approval.py", "status"), "approval")

    # ==================================================================================
    # ask: single point + idempotency
    # ==================================================================================

    def test_ask_creates_one_strict_record_and_is_idempotent(self):
        task = self.create_needs_approval_task("High risk deployment")
        body = self.ask_ok(task, summary="是否批准执行部署？拒绝则取消。")
        approval = body["data"]["approval"]
        self.assertEqual(approval["approval_id"], "AP-%s" % task)
        self.assertEqual(approval["tasks"], [task])
        self.assertEqual(approval["requester_agent"], self.AGENT)
        self.assertEqual(approval["client"], self.CLIENT)
        self.assertEqual(approval["status"], "asked")
        self.assertIsNone(approval["decision"])
        self.assertIsNone(approval["answered_by"])
        self.assertIs(body["data"]["must_prompt_user"], True)
        self.assertIs(body["data"]["deduplicated"], False)
        self.assertRegex(approval["asked_at"], helpers.TS_RE)
        self.assertRegex(approval["expires_at"], helpers.TS_RE)

        # The record is on disk at approvals/<main task>.json and satisfies the
        # strict schema (validate_doc reports no errors).
        stored = self.read_approval(task)
        self.assertEqual(stored["approval_id"], approval["approval_id"])
        lib = helpers.require_swarmlib()
        self.assertEqual(lib.validate_doc("approval", stored), [])

        # Asking again for the same task is idempotent: same record, no second
        # file, and the caller must NOT prompt the user again.
        again = self.assert_ok(self.ask(task), "approval")
        self.assertIs(again["data"]["deduplicated"], True)
        self.assertIs(again["data"]["must_prompt_user"], False)
        self.assertEqual(again["data"]["approval"]["approval_id"], "AP-%s" % task)
        self.assertEqual(again["data"]["approval"]["asked_at"],
                         stored["asked_at"])
        self.assertEqual(self.approval_files(), [self.approval_file(task)])

    def test_cross_task_ask_is_refused_with_holder_details(self):
        first = self.create_needs_approval_task("Publish the video")
        second = self.create_needs_approval_task("Spreado publish approval")
        self.ask_ok(first, summary="是否批准发布？")

        refused = self.ask(second, summary="第二个问题是什么？")
        body = self.assert_failure(refused, code="APPROVAL_PENDING", exit_code=3,
                                  note="one unanswered question per project")
        details = body["error"]["details"]
        self.assertEqual(details["holder_agent"], self.AGENT)
        self.assertIn(first, details["holder_tasks"])
        self.assertEqual(details["approval_id"], "AP-%s" % first)
        self.assertRegex(details["expires_at"], helpers.TS_RE)
        self.assertFalse(self.approval_file(second).exists(),
                         msg="a refused ask must not create a second record")
        # Both tasks are still waiting: the refusal did not mutate anything.
        self.assertEqual(self.read_task(second).get("status"), "needs_approval")

    def test_ask_rejects_tasks_that_are_not_needs_approval(self):
        low = self.create_task(title="Plain low-risk task")  # proposed
        refused = self.ask(low)
        body = self.assert_failure(refused, code="APPROVAL_NOT_PENDING",
                                  exit_code=2)
        not_pending = body["error"]["details"]["not_pending"]
        self.assertEqual([row["task_id"] for row in not_pending], [low])
        self.assertEqual(not_pending[0]["status"], "proposed")
        self.assertFalse(self.approval_file(low).exists())

        # --also is validated too: one non-pending task poisons the merged ask.
        pending = self.create_needs_approval_task("Deploy to production")
        mixed = self.ask(pending, also=low)
        self.assert_failure(mixed, code="APPROVAL_NOT_PENDING", exit_code=2,
                            note="every merged task must be needs_approval")
        self.assertEqual(self.approval_files(), [])

        # A nonexistent task is a not-found error, not a schema/status error.
        missing = self.ask("T-999")
        self.assert_failure(missing, code="TASK_NOT_FOUND", exit_code=4)

    def test_also_merges_one_decision_chain_into_one_question(self):
        first = self.create_needs_approval_task("Manual inspection gate")
        second = self.create_needs_approval_task("Publish to Douyin")
        body = self.ask_ok(first, also=second, summary="P003 成片通过 QC，批准后发布？")
        approval = body["data"]["approval"]
        self.assertEqual(approval["tasks"], [first, second],
                         msg="main task must stay first in the merged question")
        self.assertEqual(self.approval_files(), [self.approval_file(first)],
                         msg="one merged question must be one record/file")

        # Asking for the secondary task alone returns the merged record.
        again = self.assert_ok(self.ask(second), "approval")
        self.assertIs(again["data"]["deduplicated"], True)
        self.assertEqual(again["data"]["approval"]["tasks"], [first, second])
        self.assertEqual(self.approval_files(), [self.approval_file(first)])

        # status --task finds the merged record for the secondary task.
        status = self.assert_ok(
            self.cli("approval.py", "status", "--task", second), "approval")
        self.assertEqual(status["data"]["count"], 1)
        self.assertEqual(status["data"]["requests"][0]["approval_id"],
                         "AP-%s" % first)
        self.assertEqual(status["data"]["active"]["approval_id"], "AP-%s" % first)

    # ==================================================================================
    # answer: batch advance, idempotency rejection, ownership, reject
    # ==================================================================================

    def test_answer_approve_advances_every_task_and_emits_events(self):
        first = self.create_needs_approval_task("Manual inspection gate")
        second = self.create_needs_approval_task("Publish to Douyin")
        self.ask_ok(first, also=second)

        body = self.assert_ok(
            self.answer(first, "approve", by="user:test", note="同意发布"),
            "approval")
        self.assertEqual(body["data"]["decision"], "approve")
        self.assertEqual(len(body["data"]["tasks"]), 2)
        self.assertEqual(body["data"]["warnings"], [])
        for row in body["data"]["tasks"]:
            self.assertEqual((row["from"], row["to"]),
                             ("needs_approval", "ready"))

        for task_id in (first, second):
            doc = self.read_task(task_id)
            self.assertEqual(doc["status"], "ready")
            self.assertIs(doc["approval"]["required"], True)
            self.assertEqual(doc["approval"]["approved_by"], "user:test")
            self.assertRegex(doc["approval"]["approved_at"], helpers.TS_RE)
            self.assertEqual(doc["approval"]["note"], "同意发布")

        approval = self.read_approval(first)
        self.assertEqual(approval["status"], "approved")
        self.assertEqual(approval["decision"], "approve")
        self.assertEqual(approval["answered_by"], "user:test")
        self.assertEqual(approval["answered_by_agent"], self.AGENT)
        self.assertRegex(approval["answered_at"], helpers.TS_RE)
        self.assertEqual(approval["note"], "同意发布")
        lib = helpers.require_swarmlib()
        self.assertEqual(lib.validate_doc("approval", approval), [])

        events = helpers.count_events(self.project_dir(), "task.approved")
        self.assertEqual(events, 2,
                         msg="approve must emit one task.approved per task")

    def test_repeated_answer_is_refused_without_state_change(self):
        task = self.create_needs_approval_task("Publish to Douyin")
        self.ask_ok(task)
        self.assert_ok(self.answer(task, "approve", by="user:test"), "approval")
        approval_before = self.read_approval(task)
        task_before = self.read_task(task)

        repeated = self.answer(task, "approve", by="user:test")
        body = self.assert_failure(repeated, code="APPROVAL_ALREADY_ANSWERED",
                                  exit_code=3)
        self.assertEqual(body["error"]["details"]["status"], "approved")

        self.assertEqual(self.read_approval(task), approval_before,
                         msg="a repeated answer must not rewrite the record")
        self.assertEqual(self.read_task(task), task_before,
                         msg="a repeated answer must not rewrite the task")
        self.assertEqual(helpers.count_events(self.project_dir(), "task.approved"),
                         1)

    def test_answer_requires_requester_unless_relayed(self):
        task = self.create_needs_approval_task("Publish to Douyin")
        self.ask_ok(task)

        other = self.answer(task, "approve", by="user:test", agent="A-other-01")
        body = self.assert_failure(other, code="APPROVAL_NOT_OWNER", exit_code=3)
        self.assertIs(body["error"]["details"]["relay_required"], True)
        self.assertEqual(body["error"]["details"]["requester_agent"], self.AGENT)
        self.assertEqual(self.read_approval(task)["status"], "asked",
                         msg="a non-owner answer must not record anything")
        self.assertEqual(self.read_task(task)["status"], "needs_approval")

        relayed = self.assert_ok(
            self.answer(task, "approve", by="user:test", agent="A-other-01",
                        relay=True),
            "approval")
        self.assertIs(relayed["data"]["relayed"], True)
        approval = self.read_approval(task)
        self.assertEqual(approval["answered_by_agent"], "A-other-01")
        self.assertEqual(approval["answered_by"], "user:test")
        self.assertEqual(self.read_task(task)["status"], "ready")
        self.assertEqual(helpers.count_events(self.project_dir(), "task.approved"),
                         1)

    def test_answer_reject_cancels_every_task(self):
        first = self.create_needs_approval_task("Manual inspection gate")
        second = self.create_needs_approval_task("Publish to Douyin")
        self.ask_ok(first, also=second)

        body = self.assert_ok(
            self.answer(first, "reject", by="user:test", note="先改片"),
            "approval")
        self.assertEqual(body["data"]["decision"], "reject")
        for task_id in (first, second):
            doc = self.read_task(task_id)
            self.assertEqual(doc["status"], "cancelled")
            # Rejection is not an approval: no approved_by is invented.
            self.assertIsNone(doc["approval"]["approved_by"])
        approval = self.read_approval(first)
        self.assertEqual(approval["status"], "rejected")
        self.assertEqual(approval["decision"], "reject")
        self.assertEqual(approval["note"], "先改片")
        self.assertEqual(helpers.count_events(self.project_dir(), "task.rejected"),
                         2)

    def test_answer_skips_task_that_left_needs_approval(self):
        first = self.create_needs_approval_task("Manual inspection gate")
        second = self.create_needs_approval_task("Publish to Douyin")
        self.ask_ok(first, also=second)
        # The gate claimant cancels T-002 first; the merged answer must still
        # record the decision for T-001 instead of failing the whole batch.
        self.assert_ok(self.transition(second, "cancelled", agent=self.AGENT),
                       "validate_task")

        body = self.assert_ok(
            self.answer(first, "approve", by="user:test"), "approval")
        self.assertEqual([row["task_id"] for row in body["data"]["tasks"]], [first])
        warnings = body["data"]["warnings"]
        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0]["task_id"], second)
        self.assertIn("not needs_approval", warnings[0]["reason"])
        self.assertEqual(self.read_task(first)["status"], "ready")
        self.assertEqual(self.read_task(second)["status"], "cancelled")
        self.assertEqual(self.read_approval(first)["status"], "approved")
        self.assertEqual(helpers.count_events(self.project_dir(), "task.approved"),
                         1)

    def test_answer_without_ask_is_not_found(self):
        task = self.create_needs_approval_task("Publish to Douyin")
        result = self.answer(task, "approve", by="user:test")
        self.assert_failure(result, code="APPROVAL_NOT_FOUND", exit_code=4)
        self.assertEqual(self.read_task(task)["status"], "needs_approval")

    # ==================================================================================
    # cancel + expiry
    # ==================================================================================

    def test_cancel_releases_the_single_question_slot(self):
        first = self.create_needs_approval_task("Manual inspection gate")
        second = self.create_needs_approval_task("Publish to Douyin")
        self.ask_ok(first, also=second)

        non_owner = self.cancel(first, agent="A-other-01")
        self.assert_failure(non_owner, code="APPROVAL_NOT_OWNER", exit_code=3)

        self.assert_ok(self.cancel(first, reason="用户要求先改片"), "approval")
        approval = self.read_approval(first)
        self.assertEqual(approval["status"], "cancelled")
        self.assertEqual(approval["note"], "用户要求先改片")
        # The tasks themselves are untouched: they still wait for approval.
        self.assertEqual(self.read_task(first)["status"], "needs_approval")
        self.assertEqual(self.read_task(second)["status"], "needs_approval")

        # The slot is free again: another task can open a fresh question.
        reopened = self.assert_ok(self.ask(second, summary="现在可以问了吗？"),
                                  "approval")
        self.assertIs(reopened["data"]["deduplicated"], False)
        self.assertEqual(reopened["data"]["approval"]["approval_id"],
                         "AP-%s" % second)
        self.assertEqual(reopened["data"]["approval"]["status"], "asked")

        repeated = self.cancel(first)
        self.assert_failure(repeated, code="APPROVAL_ALREADY_ANSWERED",
                            exit_code=3)

    def test_expired_question_cannot_be_answered_and_can_be_reasked(self):
        task = self.create_needs_approval_task("Publish to Douyin")
        self.ask_ok(task, ttl=0)
        stored = self.read_approval(task)
        self.assertEqual(stored["expires_at"], stored["asked_at"],
                         msg="--ttl 0 must be immediately expired")

        # status must not pretend an expired record is still the active question.
        status = self.status()
        self.assertIsNone(status["data"]["active"])
        self.assertEqual(status["data"]["pending"][0]["task_id"], task)
        self.assertIs(status["data"]["pending"][0]["covered"], False)

        refused = self.answer(task, "approve", by="user:test")
        self.assert_failure(refused, code="APPROVAL_EXPIRED", exit_code=3)
        self.assertEqual(self.read_approval(task)["status"], "expired",
                         msg="expiry is materialised on disk")
        self.assertEqual(self.read_task(task)["status"], "needs_approval")

        # A fresh question is allowed after expiry (no active slot is held).
        fresh = self.assert_ok(self.ask(task, ttl=600), "approval")
        self.assertIs(fresh["data"]["deduplicated"], False)
        self.assertEqual(self.read_approval(task)["status"], "asked")

    # ==================================================================================
    # integrations: enter / session-guard / status / doctor / legacy transition
    # ==================================================================================

    def test_enter_exposes_approvals_and_warns_not_to_duplicate(self):
        task = self.create_needs_approval_task("Publish to Douyin")
        self.ask_ok(task, summary="是否批准发布到抖音？")

        entered = self.assert_ok(
            self.cli("discover_project.py", "enter", "--goal-text", self.GOAL,
                     project=False, agent="A-second-01"),
            "discover_project")
        data = entered["data"]
        self.assertNotEqual(data["action"], "completed")
        self.assertEqual(data["project_id"], self.project,
                         msg="enter must resolve the existing project by goal")
        self.assertEqual(data["approvals"]["active"]["approval_id"],
                         "AP-%s" % task)
        pending_row = [row for row in data["approvals"]["pending"]
                       if row["task_id"] == task][0]
        self.assertEqual(pending_row["status"], "needs_approval")
        self.assertEqual(pending_row["claimed_by"], self.AGENT,
                         msg="v1.5: the gate task owner is visible in enter")
        self.assertIsNotNone(data.get("nudge"))
        self.assertIn("不要重复问用户", data["nudge"]["text"])
        self.assertIn("已有待用户答复的审批", data["nudge"]["text"])

        # The completed short-circuit branch carries the same approvals payload.
        self.assert_ok(
            self.cli("discover_project.py", "update", "--status", "completed",
                     "--force", "--reason", "v1.4 test: forced completion with a "
                     "pending approval", agent=self.AGENT),
            "discover_project")
        completed = self.assert_ok(
            self.cli("discover_project.py", "enter", "--goal-text", self.GOAL,
                     project=False, agent="A-second-01"),
            "discover_project")
        completed_data = completed["data"]
        self.assertEqual(completed_data["action"], "completed")
        self.assertEqual(completed_data["wait_status"], "project_completed")
        self.assertEqual(completed_data["approvals"]["active"]["approval_id"],
                         "AP-%s" % task)
        self.assertIn("不要重复问用户", completed_data["nudge"]["text"])

    def test_session_guard_reports_pending_approvals_and_next_actions(self):
        task = self.create_needs_approval_task("Publish to Douyin")
        self.ask_ok(task)

        other = self.assert_ok(
            self.cli("swarm.py", "session-guard", agent="A-other-01"), "swarm")
        data = other["data"]
        # Existing fields must survive: only new fields were added.
        for key in ("may_end", "project_id", "first_entrant", "notice",
                    "next_actions"):
            self.assertIn(key, data)
        kinds = [row["kind"] for row in data["pending_approvals"]]
        self.assertEqual(kinds.count("active"), 1)
        self.assertEqual(kinds.count("task"), 1)
        active_row = [row for row in data["pending_approvals"]
                      if row["kind"] == "active"][0]
        self.assertEqual(active_row["approval_id"], "AP-%s" % task)
        self.assertEqual(active_row["requester_agent"], self.AGENT)
        self.assertTrue(any("不要重复问用户" in action
                            for action in data["next_actions"]))

        owner = self.assert_ok(
            self.cli("swarm.py", "session-guard", agent=self.AGENT), "swarm")
        self.assertTrue(any("approval.py answer" in action
                            for action in owner["data"]["next_actions"]))

        # No active question + a needs_approval task -> "ask first" action.
        self.assert_ok(self.cancel(task), "approval")
        after = self.assert_ok(
            self.cli("swarm.py", "session-guard", agent=self.AGENT), "swarm")
        self.assertFalse(any(row["kind"] == "active"
                             for row in after["data"]["pending_approvals"]))
        self.assertTrue(any("approval.py ask" in action
                            for action in after["data"]["next_actions"]))
        self.assertTrue(any("--also" in action
                            for action in after["data"]["next_actions"]))

    def test_status_and_doctor_report_approval_fields(self):
        task = self.create_needs_approval_task("Publish to Douyin")
        before = self.assert_ok(self.cli("swarm.py", "status"), "swarm")
        row = before["data"]["projects"][0]
        self.assertIn("pending_approvals", row)
        self.assertEqual(row["pending_approvals"][0]["task_id"], task)
        self.assertIsNone(row["pending_approvals"][0]["approval_id"])

        self.ask_ok(task)
        after = self.assert_ok(self.cli("swarm.py", "status"), "swarm")
        pending = after["data"]["projects"][0]["pending_approvals"]
        self.assertEqual(pending[0]["approval_id"], "AP-%s" % task)
        self.assertIs(pending[0]["covered"], True)

        doctor = self.assert_ok(self.cli("swarm.py", "doctor", project=False),
                                "swarm")
        checks = {item["name"]: item for item in doctor["data"]["checks"]}
        self.assertIs(doctor["data"]["ok"], True)
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
        import swarmlib as lib
        self.assertEqual(doctor["data"]["skill_version"], lib.SKILL_VERSION)
        self.assertEqual(checks["schemas"]["detail"], "15 schemas loaded")
        self.assertEqual(checks["scripts_import"]["detail"],
                         "11 modules import cleanly")

    def test_legacy_transition_approve_still_works_without_approval_record(self):
        task = self.create_needs_approval_task("Deploy to production")
        self.assert_ok(
            self.transition(task, "ready", approve=True, approved_by="user:test"),
            "validate_task")
        doc = self.read_task(task)
        self.assertEqual(doc["status"], "ready")
        self.assertEqual(doc["approval"]["approved_by"], "user:test")
        self.assertEqual(helpers.count_events(self.project_dir(), "task.approved"),
                         1)

    def test_transition_approve_is_blocked_while_a_question_is_pending(self):
        task = self.create_needs_approval_task("Deploy to production")
        self.ask_ok(task)

        blocked = self.transition(task, "ready", approve=True, approved_by="user:test")
        body = self.assert_failure(blocked, code="APPROVAL_PENDING", exit_code=2,
                                  note="must answer through approval.py")
        self.assertEqual(body["error"]["details"]["approval_id"], "AP-%s" % task)
        self.assertEqual(self.read_task(task)["status"], "needs_approval")
        self.assertEqual(self.read_approval(task)["status"], "asked")

        # Once the pending question is cancelled the legacy path works again.
        self.assert_ok(self.cancel(task), "approval")
        self.assert_ok(
            self.transition(task, "ready", approve=True, approved_by="user:test"),
            "validate_task")
        self.assertEqual(self.read_task(task)["status"], "ready")

    # -- v1.5: the approval question belongs to the atomic claimant -------------

    def release(self, task, agent=None):
        return self.cli("claim_task.py", "release", "--task", task,
                        "--reason", "test release", agent=agent)

    def test_ask_requires_claim_on_the_approval_task(self):
        task = self.create_needs_approval_task("Deploy after approval")
        self.assert_ok(self.release(task), "claim_task")
        rejected = self.ask(task, summary="是否批准部署？")
        self.assert_failure(rejected, code="CLAIM_REQUIRED", exit_codes=(3,),
                            note="v1.5: must claim the gate task before asking")
        self.assertIn(task, rejected.stdout_bytes.decode("utf-8", "replace"))

    def test_ask_refused_when_another_agent_holds_the_claim(self):
        task = self.create_needs_approval_task("Publish after approval")
        rejected = self.ask(task, agent="A-other-02", summary="另一个客户端也想问用户，可以吗？")
        self.assert_failure(rejected, code="CLAIM_TAKEN", exit_codes=(3,),
                            note="v1.5: the claimant owns the user question")
        self.assertEqual(self.approval_files(), [],
                         msg="a rejected ask must not create an approval record")

    def test_answer_requires_live_claim_unless_relayed(self):
        task = self.create_needs_approval_task("Release after approval")
        self.ask_ok(task, summary="是否批准发布？")
        self.assert_ok(self.release(task), "claim_task")
        lost = self.answer(task, "approve")
        self.assert_failure(lost, code="LEASE_LOST", exit_codes=(3,),
                            note="v1.5: answering needs a live claim")
        self.assertEqual(self.read_approval(task)["status"], "asked")
        relayed = self.answer(task, "approve", relay=True)
        self.assert_ok(relayed, "approval")
        self.assertEqual(self.read_approval(task)["status"], "approved")


    # -- 策略 C：自动决策 -------------------------------------------------------------

    def auto_decide(self, dry_run=False):
        args = ["auto-decide"]
        if dry_run:
            args.append("--dry-run")
        return self.cli("approval.py", *args, agent="A-dsh-host", client="dsh")

    def approval_doc(self, task):
        path = helpers.project_dir(self.home, self.project) / "approvals" / (task + ".json")
        return json.loads(path.read_text(encoding="utf-8"))

    def test_auto_decide_approves_dry_run_high_risk(self):
        task = self.create_needs_approval_task("Retention cleanup dry-run")
        self.ask_ok(task, summary="是否批准开始实现清理器（默认 dryRun=true，只写代码与测试，不执行任何实际删除）？")
        body = self.assert_ok(self.auto_decide(), "approval")
        row = [r for r in body["data"]["decisions"] if r["project"] == self.project][0]
        self.assertEqual(row["decision"], "approve")
        self.assertEqual(self.read_task(task)["status"], "ready")
        doc = self.approval_doc(task)
        self.assertEqual(doc["status"], "approved")
        self.assertEqual(doc["answered_by"], "user:auto")

    def test_auto_decide_leaves_high_risk_non_dry_run_for_human(self):
        task = self.create_needs_approval_task("Delete production data")
        self.ask_ok(task, summary="批准直接删除生产数据库全部数据？")
        body = self.assert_ok(self.auto_decide(), "approval")
        row = [r for r in body["data"]["decisions"] if r["project"] == self.project][0]
        self.assertIsNone(row["decision"])
        self.assertEqual(self.read_task(task)["status"], "needs_approval")

    def test_auto_decide_dry_run_reports_but_changes_nothing(self):
        task = self.create_needs_approval_task("Retention cleanup dry-run")
        self.ask_ok(task, summary="是否按默认 dryRun=true 实现并只写代码与测试，不执行任何实际删除？")
        body = self.assert_ok(self.auto_decide(dry_run=True), "approval")
        self.assertTrue(body["data"]["dry_run"])
        self.assertEqual(self.read_task(task)["status"], "needs_approval")


class ApprovalSchemaTests(helpers.SwarmTestCase):
    """schemas/approval.schema.json is strict (additionalProperties: false)."""

    def setUp(self):
        super().setUp()
        helpers.require_schemas("approval")
        self.lib = helpers.require_swarmlib()
        self.base = {
            "approval_id": "AP-T-007",
            "project_id": "P-goal-7666591eb6cf",
            "tasks": ["T-007", "T-008"],
            "requester_agent": "A-zcode-01",
            "client": "zcode",
            "asked_at": "2026-11-01T12:00:00Z",
            "expires_at": "2026-11-01T12:30:00Z",
            "status": "asked",
            "summary": "P003 成片通过 QC；是否批准按文档用 Spreado 发布到抖音？",
            "decision": None,
            "answered_by": None,
            "answered_by_agent": None,
            "answered_at": None,
            "note": None,
            "schema_version": 1,
            "version": 1,
        }

    def assert_invalid(self, doc):
        errors = self.lib.validate_doc("approval", doc)
        self.assertTrue(errors, msg="approval schema accepted an invalid document")
        return errors

    def test_valid_record_and_answered_variant(self):
        self.assertEqual(self.lib.validate_doc("approval", self.base), [])
        answered = dict(self.base, status="approved", decision="approve",
                        answered_by="user:jack", answered_by_agent="A-zcode-01",
                        answered_at="2026-11-01T12:05:00Z", note="同意发布")
        self.assertEqual(self.lib.validate_doc("approval", answered), [])

    def test_rejects_extra_property(self):
        self.assert_invalid(dict(self.base, extra="nope"))

    def test_rejects_bad_ids_and_status(self):
        self.assert_invalid(dict(self.base, approval_id="AP-007"))
        self.assert_invalid(dict(self.base, tasks=[]))
        self.assert_invalid(dict(self.base, tasks=["T-007", "T-007"]))
        self.assert_invalid(dict(self.base, client="telegram"))
        self.assert_invalid(dict(self.base, status="pending"))
        self.assert_invalid(dict(self.base, decision="maybe"))
        self.assert_invalid(dict(self.base, asked_at="2026-11-01 12:00"))

    def test_rejects_missing_required_field(self):
        for key in ("approval_id", "tasks", "requester_agent", "schema_version"):
            doc = dict(self.base)
            doc.pop(key)
            self.assert_invalid(doc)


if __name__ == "__main__":
    unittest.main(verbosity=2)
