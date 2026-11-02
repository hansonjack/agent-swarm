"""v1.10 mechanisms borrowed from dsh-superagent-prototype (MIT, DeepSeek).

Four adoptions, each mapped to its source idea in
``reference/dsh-superagent-mapping.md``:

* **dropped report semantics** — dsh ends a ticket whose worker found "nothing
  to do" silently (``report dropped``), resumable by a later message. Here the
  holder closes the task with ``claim_task.py drop``; any peer reopens it with
  ``validate_task.py transition --to ready``.
* **approval question discipline** — dsh asks "one concrete question at a
  time" with a hard word ceiling. ``approval.py ask`` now refuses statements,
  multi-question bundles and over-limit summaries.
* **verify-round budget** — dsh caps automated-review rounds per PR and
  escalates after the ceiling. Here ``max_verify_rounds`` rejected deliveries
  lock further submissions behind ``VERIFY_ROUNDS_EXHAUSTED`` and route the
  task to the human approval gate.
* **write-ahead intent journal** — dsh persists side effects as "stored work"
  before performing them. Multi-step commands here (``split``, delivery
  ``submit``) journal their intent into ``.pending/``; ``swarm.py recover``
  resolves whatever survived a crash.

Run from the skill root::

    python -m unittest discover -s tests -p "test_dsh_adoptions.py" -v
"""
from __future__ import annotations

import copy
import json
import sys
import unittest
from pathlib import Path

try:
    import helpers
except ImportError:  # pragma: no cover
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import helpers


ALL_CAPS = "research,design,implementation,testing,integration,verification,documentation,operations"
OTHER_AGENT = "A-test-02"


class DshAdoptionsTestCase(helpers.SwarmTestCase):
    PROJECT_NAME = "Dsh Adoptions Project"
    GOAL = "Deliver a project exercising the v1.10 borrowed mechanisms."
    DEFAULT_TASK = {
        "title": "Produce the artifact",
        "type": "implementation",
        "objective": "Produce artifacts/report.md with concrete evidence.",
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
        for agent in (self.AGENT, OTHER_AGENT):
            self.assert_ok(
                self.cli("discover_project.py", "join", "--capabilities", ALL_CAPS,
                         "--name", "adoption agent %s" % agent, agent=agent),
                "discover_project")

    # -- shared helpers -------------------------------------------------------------

    def project_dir(self):
        return helpers.project_dir(self.home, self.project)

    def pending_dir(self):
        return self.project_dir() / ".pending"

    def read_task(self, task_id):
        return helpers.read_task(self.home, self.project, task_id)

    def create_task(self, **overrides):
        draft = copy.deepcopy(self.DEFAULT_TASK)
        draft.update(overrides)
        path = self.write_json(self.next_draft_path("task"), draft)
        body = self.assert_ok(
            self.cli("validate_task.py", "create", "--file", str(path),
                     "--dedup-mode", "off", "--ready"),
            "validate_task")
        return body["data"]["task"]["task_id"]

    def claim(self, task_id):
        return self.assert_ok(self.cli("claim_task.py", "claim", "--task", task_id),
                              "claim_task")

    def start(self, task_id):
        return self.assert_ok(self.cli("claim_task.py", "start", "--task", task_id),
                              "claim_task")

    def write_artifact(self):
        path = self.project_dir() / "artifacts" / "report.md"
        helpers.write_text_file(path, "v1.10 adoption artifact\n")
        return helpers.sha256_of(path)

    def delivery_draft(self, *, acceptance_passed=True):
        digest, size = self.write_artifact()
        return {
            "project_id": self.project,
            "task_id": self.task,
            "agent_id": self.AGENT,
            "summary": "Delivered artifacts/report.md for the adoption test.",
            "artifacts": [{"path": "artifacts/report.md", "sha256": digest,
                           "bytes": size}],
            "tests": [{"command": "python -m unittest", "exit_code": 0,
                       "result_path": None}],
            "acceptance": [{
                "criterion": self.DEFAULT_TASK["acceptance_criteria"][0],
                "passed": acceptance_passed,
                "evidence": "artifacts/report.md#L1",
            }],
            "known_limits": [],
            "follow_ups": [],
        }

    def submit_draft(self, draft):
        path = self.write_json(self.next_draft_path("delivery"), draft)
        return self.cli("validate_delivery.py", "submit", "--task", self.task,
                        "--file", str(path))

    def submit_ok(self, **kwargs):
        body = self.assert_ok(self.submit_draft(self.delivery_draft(**kwargs)),
                              "validate_delivery")
        return body["data"]["delivery"]["delivery_id"]

    def rejected_round(self):
        """One full rejected round: submit, then a verifier rejects it.

        v1.11 handoff: rejection returns the task to ``ready`` with no holder,
        so the author must claim it again before the next submission.
        """
        body = self.assert_ok(self.submit_draft(self.delivery_draft(
            acceptance_passed=False)), "validate_delivery")
        delivery_id = body["data"]["delivery"]["delivery_id"]
        self.assert_failure(
            self.cli("validate_delivery.py", "verify", "--task", self.task,
                     "--by", OTHER_AGENT, agent=OTHER_AGENT),
            exit_code=2, note="verify must reject acceptance_passed=false")
        self.claim(self.task)
        return delivery_id

    def events_text(self):
        texts = []
        for path in sorted((self.project_dir() / "board" / "events").glob("*.jsonl")):
            texts.append(path.read_text(encoding="utf-8"))
        return "\n".join(texts)


# ==================================================================================
# 1. dropped report semantics
# ==================================================================================

class DropReportTests(DshAdoptionsTestCase):

    def test_drop_closes_task_with_reason_and_event(self):
        task_id = self.create_task()
        self.claim(task_id)
        self.start(task_id)
        body = self.assert_ok(
            self.cli("claim_task.py", "drop", "--task", task_id,
                     "--reason", "与已完成的 T-000 重复，无需再做"),
            "claim_task")
        self.assertEqual(body["data"]["to"], "dropped")
        task = self.read_task(task_id)
        self.assertEqual(task["status"], "dropped")
        self.assertIsNone(task["claim"])
        self.assertIn("dropped by", task["notes"])
        self.assertFalse((self.project_dir() / "board" / "claims" /
                          ("%s.json" % task_id)).exists(),
                         msg="live claim file must be gone")
        history = list((self.project_dir() / "board" / "claims" / "history")
                       .glob("%s.*.json" % task_id))
        self.assertTrue(history, msg="claim must be archived to history")
        self.assertIn("task.dropped", self.events_text())

    def test_drop_is_holder_only(self):
        task_id = self.create_task()
        self.claim(task_id)
        self.assert_failure(
            self.cli("claim_task.py", "drop", "--task", task_id,
                     "--reason", "not mine", agent=OTHER_AGENT),
            exit_code=3, note="a non-holder must not drop the task")

    def test_drop_requires_reason(self):
        task_id = self.create_task()
        self.claim(task_id)
        self.assert_failure(
            self.cli("claim_task.py", "drop", "--task", task_id, "--reason", ""),
            exit_code=2, note="dropping without a reason must be refused")

    def test_drop_needs_a_live_claim(self):
        task_id = self.create_task()  # ready, never claimed
        self.assert_failure(
            self.cli("claim_task.py", "drop", "--task", task_id,
                     "--reason", "nothing to do"),
            exit_code=3, note="drop requires holding the task")

    def test_dropped_reopens_and_is_claimable_again(self):
        task_id = self.create_task()
        self.claim(task_id)
        self.start(task_id)
        self.assert_ok(
            self.cli("claim_task.py", "drop", "--task", task_id,
                     "--reason", "产品已下架"), "claim_task")
        body = self.assert_ok(
            self.cli("validate_task.py", "transition", "--task", task_id,
                     "--to", "ready", "--reason", "产品重新上架"),
            "validate_task")
        self.assertEqual(self.read_task(task_id)["status"], "ready")
        # a peer can pick the reopened task right up
        self.assert_ok(self.cli("claim_task.py", "claim", "--task", task_id,
                                agent=OTHER_AGENT), "claim_task")

    def test_dropped_does_not_block_completion_and_lints_clean(self):
        task_id = self.create_task()
        self.claim(task_id)
        self.assert_ok(
            self.cli("claim_task.py", "drop", "--task", task_id,
                     "--reason", "不复现"), "claim_task")
        lint = self.assert_ok(self.cli("validate_task.py", "lint"), "validate_task")
        self.assertEqual(lint["data"]["counts"]["errors"]
                         if "errors" in lint["data"]["counts"]
                         else 0, 0, msg="lint must be clean after a drop")
        status = self.assert_ok(self.cli("swarm.py", "status"), "swarm")
        row = status["data"]["projects"][0]
        self.assertEqual(row["open_tasks"], 0,
                         msg="dropped is terminal and must not block completion")

    def test_lint_warns_when_dropped_without_reason(self):
        task_id = self.create_task()
        self.claim(task_id)
        self.assert_ok(
            self.cli("claim_task.py", "drop", "--task", task_id,
                     "--reason", "x"), "claim_task")
        # simulate a hand-made drop without notes
        task_path = self.project_dir() / "board" / "tasks" / ("%s.json" % task_id)
        doc = json.loads(task_path.read_text(encoding="utf-8"))
        doc["notes"] = ""
        task_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
        lint = self.assert_ok(self.cli("validate_task.py", "lint"), "validate_task")
        warnings = json.dumps(lint["data"]["warnings"])
        self.assertIn("DROPPED_WITHOUT_REASON", warnings)


# ==================================================================================
# 2. approval question discipline
# ==================================================================================

class ApprovalQuestionDisciplineTests(DshAdoptionsTestCase):
    DEFAULT_TASK = dict(DshAdoptionsTestCase.DEFAULT_TASK, risk_level="high")

    def gate_task(self):
        path = self.write_json(self.next_draft_path("task"), self.DEFAULT_TASK)
        body = self.assert_ok(
            self.cli("validate_task.py", "create", "--file", str(path),
                     "--dedup-mode", "off"), "validate_task")
        task_id = body["data"]["task"]["task_id"]
        self.assertEqual(self.read_task(task_id)["status"], "needs_approval")
        # v1.5: the asker must hold the gate claim before asking the user
        self.assert_ok(self.cli("claim_task.py", "claim", "--task", task_id),
                       "claim_task")
        return task_id

    def ask(self, task_id, summary):
        return self.cli("approval.py", "ask", "--task", task_id,
                        "--summary", summary, "--ttl", "600")

    def test_statement_summary_is_refused(self):
        task_id = self.gate_task()
        result = self.ask(task_id, "已按文档完成发布，任务全部通过。")
        self.assert_failure(result, code="APPROVAL_SUMMARY_INVALID", exit_code=2,
                            note="a statement is not a question")

    def test_multi_question_summary_is_refused(self):
        task_id = self.gate_task()
        result = self.ask(task_id,
                          "是否批准发布？另外测试通过了吗？")
        self.assert_failure(result, code="APPROVAL_SUMMARY_INVALID", exit_code=2,
                            note="one question at a time")

    def test_over_limit_summary_is_refused(self):
        task_id = self.gate_task()
        long_question = ("这是一段很长的背景介绍，包含大量与决策无关的细节，"
                         "用来突破一百个词的硬上限。") * 8 + "是否批准？"
        result = self.ask(task_id, long_question)
        self.assert_failure(result, code="APPROVAL_SUMMARY_INVALID", exit_code=2,
                            note="word ceiling must be enforced")

    def test_single_concrete_question_passes(self):
        task_id = self.gate_task()
        body = self.assert_ok(
            self.ask(task_id, "P003 成片已通过独立 QC；是否批准发布到抖音？"),
            "approval")
        self.assertIn("是否批准", body["data"]["approval"]["summary"])

    def test_default_summary_is_a_valid_question(self):
        task_id = self.gate_task()
        body = self.assert_ok(
            self.cli("approval.py", "ask", "--task", task_id, "--ttl", "600"),
            "approval")
        summary = body["data"]["approval"]["summary"]
        self.assertTrue(summary.endswith("是否批准？"),
                        msg="default summary must itself obey the discipline")


# ==================================================================================
# 3. verify-round budget
# ==================================================================================

class VerifyRoundBudgetTests(DshAdoptionsTestCase):

    def test_budget_exhaustion_locks_submit_and_routes_to_human(self):
        self.task = self.create_task()
        self.claim(self.task)
        self.start(self.task)
        for expected_round in (1, 2, 3):
            body = self.assert_ok(self.submit_draft(self.delivery_draft(
                acceptance_passed=False)), "validate_delivery")
            self.assertEqual(body["data"]["verify_round"], expected_round)
            self.assert_failure(
                self.cli("validate_delivery.py", "verify", "--task", self.task,
                         "--by", OTHER_AGENT, agent=OTHER_AGENT),
                exit_code=2, note="round %d rejects" % expected_round)
            # v1.11 handoff: rejection leaves the task ready/unclaimed.
            self.claim(self.task)
        fourth = self.submit_draft(self.delivery_draft(acceptance_passed=False))
        self.assert_failure(fourth, code="VERIFY_ROUNDS_EXHAUSTED", exit_code=5,
                            note="the fourth round must be refused")
        # The refused submit left the claim in place. Start the task so it can be
        # escalated from in_progress -> needs_approval (the gate keeps the claim).
        self.start(self.task)
        self.assert_ok(
            self.cli("validate_task.py", "transition", "--to", "needs_approval",
                     "--task", self.task,
                     "--reason", "verify rounds exhausted"), "validate_task")
        # the gate must be claimed before its holder may ask the user (the
        # transition to needs_approval carries no claim)
        self.claim(self.task)
        self.assert_ok(
            self.cli("approval.py", "ask", "--task", self.task,
                     "--summary", "三轮验收均未通过，是否允许继续返工？",
                     "--ttl", "600"), "approval")
        self.assert_ok(
            self.cli("approval.py", "answer", "--task", self.task,
                     "--decision", "approve", "--by", "user:test",
                     "--note", "继续修"), "approval")
        self.assertEqual(self.read_task(self.task)["status"], "ready",
                         msg="approval unlocks the task for a fresh claim")

    def test_last_allowed_round_emits_budget_warning(self):
        self.task = self.create_task()
        self.claim(self.task)
        self.start(self.task)
        for _ in range(2):
            self.rejected_round()
        body = self.assert_ok(self.submit_draft(self.delivery_draft()),
                              "validate_delivery")
        self.assertEqual(body["data"]["verify_round"], 3)
        self.assertEqual(body["data"]["max_verify_rounds"], 3)
        self.assertIn("verify_rounds", self.events_text(),
                      msg="a budget.warning event must mark the last round")

    def test_verify_round_budget_is_configurable(self):
        config = {"version": 1, "defaults": {"max_verify_rounds": 1}}
        (self.home / "swarm.config.json").write_text(
            json.dumps(config), encoding="utf-8")
        self.task = self.create_task()
        self.claim(self.task)
        self.start(self.task)
        self.rejected_round()
        second = self.submit_draft(self.delivery_draft(acceptance_passed=False))
        self.assert_failure(second, code="VERIFY_ROUNDS_EXHAUSTED", exit_code=5,
                            note="a configured budget of 1 must bind")


# ==================================================================================
# 4. write-ahead intent journal
# ==================================================================================

class IntentJournalTests(DshAdoptionsTestCase):

    def pending_files(self):
        directory = self.pending_dir()
        if not directory.is_dir():
            return []
        return sorted(path for path in directory.glob("*.json") if path.is_file())

    def test_submit_leaves_no_pending_intent(self):
        self.task = self.create_task()
        self.claim(self.task)
        self.start(self.task)
        self.submit_ok()
        self.assertEqual(self.pending_files(), [],
                         msg="a successful submit must clear its intent")

    def test_split_leaves_no_pending_intent(self):
        parent = self.create_task()
        self.claim(parent)
        children = []
        for index in range(2):
            children.append({
                "title": "child %d" % index,
                "type": "implementation",
                "objective": "child step %d of the split" % index,
                "inputs": [], "outputs": ["artifacts/c%d.md" % index],
                "dependencies": [], "acceptance_criteria": ["c%d exists" % index],
                "required_capabilities": ["implementation"],
                "estimated_cost": 2, "priority": 50, "risk_level": "low",
            })
        path = self.write_json(self.next_draft_path("children"), children)
        self.assert_ok(
            self.cli("validate_task.py", "split", "--task", parent,
                     "--file", str(path), "--reason", "split for parallelism"),
            "validate_task")
        self.assertEqual(self.pending_files(), [],
                         msg="a successful split must clear its intent")
        self.assertEqual(self.read_task(parent)["status"], "blocked")

    def test_recover_rolls_back_crashed_split(self):
        # Simulate the crash window: children were allocated, the parent CAS
        # never ran (parent still ready), the process died with the journal
        # entry on disk.
        parent = self.create_task()
        orphan = self.project_dir() / "board" / "tasks" / "T-099.json"
        orphan.write_text(json.dumps({"task_id": "T-099", "status": "ready"},
                                     ensure_ascii=False) + "\n", encoding="utf-8")
        intent = {
            "intent_key": "split-%s-crash" % parent,
            "command": "validate_task.split",
            "agent_id": self.AGENT,
            "task_id": parent,
            "files": ["board/tasks/T-099.json"],
            "expect_status": "blocked",
            "created_at": "2026-11-02T00:00:00Z",
        }
        self.pending_dir().mkdir(parents=True, exist_ok=True)
        (self.pending_dir() / ("split-%s-crash.json" % parent)).write_text(
            json.dumps(intent) + "\n", encoding="utf-8")
        # status must surface the crashed command first
        status = self.assert_ok(self.cli("swarm.py", "status"), "swarm")
        row = status["data"]["projects"][0]
        self.assertTrue(row["stale_intents"],
                        msg="status must list surviving intents")
        body = self.assert_ok(self.cli("swarm.py", "recover"), "swarm")
        report = body["data"]["projects"][0]
        self.assertEqual(report["rolled_back"], 1)
        self.assertFalse(orphan.exists(), msg="orphan child must be removed")
        self.assertEqual(self.pending_files(), [])
        self.assertEqual(self.read_task(parent)["status"], "ready",
                         msg="the untouched parent stays ready")

    def test_recover_clears_completed_intent_without_touching_files(self):
        self.task = self.create_task()
        self.claim(self.task)
        self.start(self.task)
        body = self.submit_ok()
        delivery_file = (self.project_dir() / "delivery"
                         / ("%s.json" % body))
        self.assertTrue(delivery_file.exists())
        # crash between the task CAS (done: task is review) and cleanup
        intent = {
            "intent_key": "submit-crash",
            "command": "validate_delivery.submit",
            "agent_id": self.AGENT,
            "task_id": self.task,
            "files": ["delivery/%s.json" % body],
            "expect_status": "review",
            "created_at": "2026-11-02T00:00:00Z",
        }
        self.pending_dir().mkdir(parents=True, exist_ok=True)
        (self.pending_dir() / "submit-crash.json").write_text(
            json.dumps(intent) + "\n", encoding="utf-8")
        result = self.assert_ok(self.cli("swarm.py", "recover"), "swarm")
        self.assertEqual(result["data"]["projects"][0]["cleared"], 1)
        self.assertTrue(delivery_file.exists(),
                        msg="a completed command keeps its delivery")
        self.assertEqual(self.read_task(self.task)["status"], "review")

    def test_recover_reports_intent_without_files(self):
        self.pending_dir().mkdir(parents=True, exist_ok=True)
        (self.pending_dir() / "mystery.json").write_text(json.dumps({
            "intent_key": "mystery", "command": "unknown.command",
            "created_at": "2026-11-02T00:00:00Z"}) + "\n", encoding="utf-8")
        result = self.assert_ok(self.cli("swarm.py", "recover"), "swarm")
        self.assertEqual(result["data"]["projects"][0]["reported"], 1)
        self.assertEqual(self.pending_files(), [])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
