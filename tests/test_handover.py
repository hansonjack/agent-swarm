"""v1.14 handover: checkpoints, yield/take, watchdog, resume continuity.

The failure this pins: an Agent's compute is an LLM. A rate limit (429) or an
empty balance (402) kills that Agent mid-task while it still holds the task and
its lease. Two consequences are tested here:

  * the work must not be lost - every lease cycle records structured progress
    and context, and a yield writes a resume bundle;
  * the pool must not stall - a stale checkpoint lets a watchdog hand the task
    back, and the next Agent resumes at ``next_step`` instead of restarting.

Rules followed (CONTRACT  11): stdlib only, own temp home per test, assertions
on exit codes and the single-JSON envelope.
"""
from __future__ import annotations

import json

try:
    import helpers
except ImportError:  # pragma: no cover
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import helpers


class HandoverTestCase(helpers.SwarmTestCase):
    AGENT = "A-ho-01"
    SECOND = "A-ho-02"

    def setUp(self):
        super().setUp()
        self.cli("init_swarm.py", "init", project=False)
        body = self.assert_ok(
            self.cli("discover_project.py", "create",
                     "--name", "Handover Regression",
                     "--goal-statement", "Pin checkpoint/yield/resume.",
                     project=False, agent=self.AGENT),
            "discover_project")
        self.project = helpers.find_first_key(body, "project_id")
        for agent in (self.AGENT, self.SECOND):
            self.assert_ok(
                self.cli("discover_project.py", "join",
                         "--capabilities", "implementation", agent=agent),
                "discover_project")
        self.task = self.create_ready_task()

    # -- helpers -------------------------------------------------------------------

    def create_ready_task(self):
        draft = {
            "title": "Handover smoke task",
            "type": "implementation",
            "objective": "Produce the artifact.",
            "inputs": [],
            "outputs": ["artifacts/smoke.txt"],
            "dependencies": [],
            "acceptance_criteria": ["artifact exists"],
            "required_capabilities": ["implementation"],
            "estimated_cost": 1,
            "priority": 50,
            "benefit": 50,
            "risk_level": "low",
        }
        path = self.home / "drafts" / "ho-smoke.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(draft), encoding="utf-8")
        body = self.assert_ok(
            self.cli("validate_task.py", "create", "--file", str(path),
                     "--ready"),
            "validate_task")
        return body["data"]["task"]["task_id"]

    def checkpoint_doc(self, **overrides):
        doc = {
            "objective": "Produce the artifact.",
            "status": "in_progress",
            "done": ["scaffolded", "wrote the first half"],
            "remaining": ["finish the second half"],
            "next_step": "append the second half to artifacts/smoke.txt",
            "workspace": {"path": str(self.home), "branch": "main",
                          "dirty_files": []},
            "do_not_redo": ["do not recreate the artifact"],
            "open_questions": ["trailing newline?"],
            "context_handles": {"notes": ["N-000001"]},
        }
        doc.update(overrides)
        return doc

    def write_checkpoint_file(self, name="ckpt.json", **overrides):
        path = self.home / name
        path.write_text(json.dumps(self.checkpoint_doc(**overrides)),
                        encoding="utf-8")
        return path

    def hold_task(self, agent=None, lease=300):
        agent = agent or self.AGENT
        self.assert_ok(self.cli("claim_task.py", "claim", "--task", self.task,
                                "--lease", str(lease), agent=agent),
                       "claim_task")
        self.assert_ok(self.cli("claim_task.py", "start", "--task", self.task,
                                agent=agent), "claim_task")

    def checkpoint(self, agent=None, **overrides):
        path = self.write_checkpoint_file(**overrides)
        return self.cli("handover.py", "checkpoint", "--task", self.task,
                        "--file", str(path), agent=agent)

    def pdir(self):
        return helpers.project_dir(self.home, self.project)

    def events_of(self, event_type):
        return helpers.count_events(self.pdir(), event_type)

    # -- checkpoint ----------------------------------------------------------------

    def test_checkpoint_numbers_sequences_and_emits_event(self):
        self.hold_task()
        first = self.assert_ok(self.checkpoint(), "handover")
        self.assertEqual(first["data"]["seq"], 1)
        self.assertEqual(first["data"]["checkpoint"]["task_id"], self.task)
        second = self.assert_ok(self.checkpoint(), "handover")
        self.assertEqual(second["data"]["seq"], 2)
        self.assertEqual(self.events_of("task.checkpoint"), 2)
        files = sorted((self.pdir() / "board" / "checkpoints" / self.task)
                       .glob("*.json"))
        self.assertEqual([path.name for path in files],
                         ["0001.json", "0002.json"])

    def test_checkpoint_rejects_incomplete_documents(self):
        self.hold_task()
        path = self.home / "bad.json"
        path.write_text(json.dumps({"done": ["x"]}), encoding="utf-8")
        body = self.assert_failure(
            self.cli("handover.py", "checkpoint", "--task", self.task,
                     "--file", str(path)),
            code="CHECKPOINT_INCOMPLETE", exit_code=helpers.EXIT_USAGE)
        self.assertTrue(body["error"]["details"]["problems"])

    def test_renew_is_a_progress_record(self):
        self.hold_task()
        flagged = self.assert_ok(
            self.cli("claim_task.py", "renew", "--task", self.task,
                     "--lease", "300"), "claim_task")
        self.assertTrue(flagged["data"]["checkpoint_missing"])
        self.assertEqual(flagged["data"]["checkpoint_misses"], 1)
        self.assert_ok(self.checkpoint(), "handover")
        reset = self.assert_ok(
            self.cli("claim_task.py", "renew", "--task", self.task,
                     "--lease", "300", "--checkpoint-file",
                     str(self.write_checkpoint_file("ckpt2.json"))),
            "claim_task")
        self.assertFalse(reset["data"]["checkpoint_missing"])
        self.assertEqual(reset["data"]["checkpoint_misses"], 0)
        self.assertIn("checkpoint_seq", reset["data"])

    def test_renew_without_checkpoint_is_blocked_after_limit(self):
        self.hold_task()
        first = self.assert_ok(
            self.cli("claim_task.py", "renew", "--task", self.task), "claim_task")
        self.assertEqual(first["data"]["checkpoint_misses"], 1)
        second = self.assert_ok(
            self.cli("claim_task.py", "renew", "--task", self.task), "claim_task")
        self.assertEqual(second["data"]["checkpoint_misses"], 2)
        self.assert_failure(
            self.cli("claim_task.py", "renew", "--task", self.task),
            code="CHECKPOINT_REQUIRED", exit_code=helpers.EXIT_POLICY)

    # -- yield ---------------------------------------------------------------------

    def test_yield_requires_a_checkpoint(self):
        self.hold_task()
        self.assert_failure(
            self.cli("handover.py", "yield", "--task", self.task,
                     "--reason", "quota_exhausted"),
            code="HANDOVER_INCOMPLETE", exit_code=helpers.EXIT_USAGE)

    def test_yield_returns_task_to_pool_with_bundle(self):
        self.hold_task()
        self.assert_ok(self.checkpoint(), "handover")
        body = self.assert_ok(
            self.cli("handover.py", "yield", "--task", self.task,
                     "--reason", "quota_exhausted"), "handover")
        self.assertEqual(body["data"]["to"], "ready")
        self.assertEqual(body["data"]["attempt"], 1)
        self.assertTrue(body["data"]["resume_brief"])
        task = helpers.read_task(self.home, self.project, self.task)
        self.assertEqual(task["status"], "ready")
        self.assertIsNone(task["claim"])
        self.assertEqual(helpers.live_claim_files(self.home, self.project), [])
        bundles = sorted((self.pdir() / "handovers" / self.task).glob("*.json"))
        self.assertEqual(len(bundles), 1)
        bundle = json.loads(bundles[0].read_text(encoding="utf-8"))
        self.assertEqual(bundle["reason"], "quota_exhausted")
        self.assertEqual(bundle["from_agent"], self.AGENT)
        self.assertTrue(bundle["resume_brief"])
        self.assertEqual(bundle["checkpoint"]["next_step"],
                         "append the second half to artifacts/smoke.txt")
        self.assertEqual(self.events_of("task.yielded"), 1)
        history = sorted((self.pdir() / "board" / "claims" / "history")
                         .glob("T-*.json"))
        self.assertTrue(history)

    def test_take_resumes_instead_of_restarting(self):
        self.hold_task()
        self.assert_ok(self.checkpoint(), "handover")
        self.assert_ok(self.cli("handover.py", "yield", "--task", self.task,
                                "--reason", "rate_limited"), "handover")
        body = self.assert_ok(
            self.cli("handover.py", "take", "--task", self.task,
                     "--lease", "300", agent=self.SECOND), "handover")
        self.assertEqual(body["data"]["attempt"], 2)
        self.assertEqual(body["data"]["next_step"],
                         "append the second half to artifacts/smoke.txt")
        self.assertEqual(body["data"]["do_not_redo"],
                         ["do not recreate the artifact"])
        self.assertTrue(body["data"]["resume"]["resume_brief"])
        self.assertEqual(self.events_of("task.resumed"), 1)
        task = helpers.read_task(self.home, self.project, self.task)
        self.assertIn(task["status"], ("claimed", "in_progress"))
        claim = helpers.read_live_claim(self.home, self.project, self.task)
        self.assertEqual(claim["agent_id"], self.SECOND)

    def test_yield_limit_stops_ping_pong(self):
        self.hold_task()
        self.assert_ok(self.checkpoint(), "handover")
        self.assert_ok(self.cli("handover.py", "yield", "--task", self.task,
                                "--reason", "model_error"), "handover")
        self.assertEqual(self.events_of("task.at_risk"), 0)
        self.assert_ok(self.cli("handover.py", "take", "--task", self.task,
                                agent=self.SECOND), "handover")
        self.assert_ok(self.checkpoint(agent=self.SECOND), "handover")
        self.assert_ok(self.cli("handover.py", "yield", "--task", self.task,
                                "--reason", "quota_exhausted",
                                agent=self.SECOND), "handover")
        self.assertEqual(self.events_of("task.at_risk"), 1)
        self.assert_ok(self.cli("handover.py", "take", "--task", self.task,
                                agent=self.AGENT), "handover")
        self.assert_ok(self.checkpoint(), "handover")
        self.assert_failure(
            self.cli("handover.py", "yield", "--task", self.task,
                     "--reason", "quota_exhausted"),
            code="YIELD_LIMIT_REACHED", exit_code=helpers.EXIT_POLICY)

    # -- watchdog ------------------------------------------------------------------

    def make_checkpoint_stale(self):
        self.hold_task()
        self.assert_ok(self.checkpoint(), "handover")
        path = sorted((self.pdir() / "board" / "checkpoints" / self.task)
                      .glob("*.json"))[-1]
        doc = json.loads(path.read_text(encoding="utf-8"))
        doc["ts"] = helpers.ts_seconds_ago(3600)
        path.write_text(json.dumps(doc), encoding="utf-8")
        return path

    def test_watchdog_yields_a_stale_task(self):
        self.make_checkpoint_stale()
        dry = self.assert_ok(self.cli("swarm.py", "watchdog", "--dry-run"),
                             "swarm")
        self.assertEqual(dry["data"]["would_yield"], 1)
        self.assertEqual(dry["data"]["yielded"], 0)
        body = self.assert_ok(self.cli("swarm.py", "watchdog"), "swarm")
        self.assertEqual(body["data"]["yielded"], 1)
        task = helpers.read_task(self.home, self.project, self.task)
        self.assertEqual(task["status"], "ready")
        self.assertEqual(self.events_of("task.yielded"), 1)
        self.assertEqual(self.events_of("agent.fatigued"), 1)
        bundles = sorted((self.pdir() / "handovers" / self.task).glob("*.json"))
        bundle = json.loads(bundles[0].read_text(encoding="utf-8"))
        self.assertEqual(bundle["yielded_by"], "system:watchdog")
        self.assertEqual(bundle["reason"], "inferred_stale")

    def test_watchdog_leaves_fresh_checkpoints_alone(self):
        self.hold_task()
        self.assert_ok(self.checkpoint(), "handover")
        body = self.assert_ok(self.cli("swarm.py", "watchdog"), "swarm")
        self.assertEqual(body["data"]["yielded"], 0)
        task = helpers.read_task(self.home, self.project, self.task)
        self.assertEqual(task["status"], "in_progress")

    # -- status --------------------------------------------------------------------

    def test_status_reports_checkpoint_age(self):
        self.hold_task()
        self.assert_ok(self.checkpoint(), "handover")
        body = self.assert_ok(self.cli("handover.py", "status"), "handover")
        row = body["data"]["tasks"][0]
        self.assertEqual(row["task_id"], self.task)
        self.assertEqual(row["checkpoint_seq"], 1)
        self.assertFalse(row["checkpoint_stale"])
        self.assertEqual(row["yields"], 0)
        self.assertIn("next_step", row)


    def test_yielded_claim_history_passes_claim_schema(self):
        import sys

        sys.path.insert(0, str(helpers.SCRIPTS_DIR))
        import swarmlib as lib

        self.hold_task()
        live = helpers.read_live_claim(self.home, self.project, self.task)
        self.assertEqual(lib.validate_doc('claim', live), [],
                         msg='live claims must keep validating unchanged')

        self.assert_ok(self.checkpoint(), 'handover')
        self.assert_ok(self.cli('handover.py', 'yield', '--task', self.task,
                                '--reason', 'quota_exhausted'), 'handover')
        history_path = (self.pdir() / 'board' / 'claims' / 'history'
                        / ('%s.1.json' % self.task))
        claim = json.loads(history_path.read_text(encoding='utf-8'))
        self.assertEqual(claim['status'], 'yielded')
        self.assertEqual(claim['yield_reason'], 'quota_exhausted')
        self.assertEqual(claim['yielded_by'], self.AGENT)
        self.assertEqual(lib.validate_doc('claim', claim), [],
                         msg='yielded history must pass the claim schema')

        unknown = dict(claim, status='definitely_not_a_status')
        self.assertTrue(lib.validate_doc('claim', unknown),
                        msg='unknown claim status must stay rejected')
