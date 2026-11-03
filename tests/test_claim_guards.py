"""v1.13.8 claim-guard regression tests (P1-13.8 incident).

The incident (project P-goal-11456f4e0932, 2026-11-03): a heads-down agent
renewed T-002 at 14:11, claimed T-004 at 14:28 (refreshing ``last_seen`` but
not the first lease), T-002's lease expired at 14:41, a coordinator took the
task over at 14:44 and redid the work — and the takeover left T-002/T-004 in
the old holder's ``current_tasks`` forever, deadlocking it at
``max_concurrency == 2``.

These tests pin the four fixes:
  1. takeover retires the old holder's ``current_tasks`` slot;
  2. ``current_tasks`` self-heals (reconcile) on heartbeat and before the
     concurrency check, so stale bookkeeping can never block new claims;
  3. leases follow liveness: any board touch (ensure_agent / heartbeat)
     auto-renews this agent's near-expiry live claims;
  4. takeover refuses an expired claim whose holder heartbeated after expiry
     (HOLDER_STILL_ALIVE) unless ``--force``.
"""
from __future__ import annotations

import json
import time

try:
    import helpers
except ImportError:  # pragma: no cover
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import helpers


class ClaimGuardTestCase(helpers.SwarmTestCase):
    AGENT = "A-test-01"

    def setUp(self):
        super().setUp()
        self.cli("init_swarm.py", "init", project=False)
        result = self.cli("discover_project.py", "create",
                          "--name", "Claim Guard Regression",
                          "--goal-statement", "Pin the P1-13.8 claim fixes.",
                          project=False, agent="A-test-01")
        body = self.assert_ok(result, "discover_project")
        self.project = helpers.find_first_key(body, "project_id")
        for agent in ("A-test-01", "A-test-02"):
            self.assert_ok(
                self.cli("discover_project.py", "join",
                         "--capabilities", "implementation", agent=agent),
                "discover_project")

    # -- helpers -------------------------------------------------------------------

    def create_ready_task(self, title, outputs):
        draft = {
            "title": title,
            "type": "implementation",
            "objective": "Produce the artifact for %s." % title,
            "inputs": [],
            "outputs": [outputs],
            "dependencies": [],
            "acceptance_criteria": ["artifact exists"],
            "required_capabilities": ["implementation"],
            "estimated_cost": 1,
            "priority": 50,
            "benefit": 50,
            "risk_level": "low",
        }
        path = self.home / "drafts" / ("%s.json" % title.replace(" ", "-"))
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(draft), encoding="utf-8")
        result = self.cli("validate_task.py", "create", "--file", str(path),
                          "--ready", agent="A-test-01")
        body = self.assert_ok(result, "validate_task")
        return helpers.find_first_key(body, "task_id")

    def agent_doc(self, agent):
        pdir = helpers.project_dir(self.home, self.project)
        return helpers.read_json_file(pdir / "agents" / ("%s.json" % agent))

    def heartbeat(self, agent):
        return self.cli("publish_event.py", "heartbeat", agent=agent)

    def takeover(self, task, agent="A-test-02", force=False, lease=120):
        args = ["takeover", "--task", task, "--lease", str(lease),
                "--reason", "test takeover"]
        if force:
            args.append("--force")
        return self.cli("claim_task.py", *args, agent=agent)


class TakeoverBudgetCleanupTests(ClaimGuardTestCase):
    def test_takeover_clears_old_holder_current_tasks(self):
        task = self.create_ready_task("budget cleanup", "artifacts/budget.md")
        self.assert_ok(self.cli("claim_task.py", "claim", "--task", task,
                                "--lease", "1", agent="A-test-01"),
                       "claim_task")
        self.assertIn(task, self.agent_doc("A-test-01")["current_tasks"])
        time.sleep(2.5)  # lease=1s -> expired
        body = self.assert_ok(self.takeover(task), "claim_task")
        self.assertEqual(body["data"]["claim"]["agent_id"], "A-test-02")
        self.assertNotIn(task, self.agent_doc("A-test-01").get("current_tasks") or [],
                         msg="v1.13.8: takeover must retire the old holder's "
                             "concurrency slot (P1-13.8 deadlock)")
        self.assertIn(task, self.agent_doc("A-test-02")["current_tasks"])


class ReconcileSelfHealTests(ClaimGuardTestCase):
    def test_heartbeat_heals_stale_current_tasks(self):
        task = self.create_ready_task("stale heal", "artifacts/stale.md")
        self.assert_ok(self.cli("claim_task.py", "claim", "--task", task,
                                "--lease", "1", agent="A-test-01"),
                       "claim_task")
        time.sleep(2.5)
        # simulate the pre-v1.13.8 takeover residue: claim retired elsewhere
        # (expired + taken over) but the entry stays in current_tasks
        self.assert_ok(self.takeover(task), "claim_task")
        pdir = helpers.project_dir(self.home, self.project)
        doc_path = pdir / "agents" / "A-test-01.json"
        doc = helpers.read_json_file(doc_path)
        doc["current_tasks"] = [task]
        doc_path.write_text(json.dumps(doc), encoding="utf-8")

        body = self.assert_ok(self.heartbeat("A-test-01"), "publish_event")
        self.assertEqual(body["data"].get("reconciled"), [task],
                         msg="v1.13.8: heartbeat reconciles current_tasks "
                             "against live claims")
        self.assertEqual(self.agent_doc("A-test-01").get("current_tasks"), [])

    def test_stale_budget_does_not_block_new_claim(self):
        t1 = self.create_ready_task("stale one", "artifacts/one.md")
        t2 = self.create_ready_task("stale two", "artifacts/two.md")
        self.assert_ok(self.cli("claim_task.py", "claim", "--task", t1,
                                "--lease", "1", agent="A-test-01"),
                       "claim_task")
        time.sleep(2.5)
        self.assert_ok(self.takeover(t1), "claim_task")
        # poison the doc the way the old bug left it (max_concurrency 2, both
        # slots consumed by a stale entry + a fabricated one)
        pdir = helpers.project_dir(self.home, self.project)
        doc_path = pdir / "agents" / "A-test-01.json"
        doc = helpers.read_json_file(doc_path)
        doc["current_tasks"] = [t1, t2]
        doc_path.write_text(json.dumps(doc), encoding="utf-8")

        # no heartbeat first: the concurrency check itself must heal
        result = self.cli("claim_task.py", "claim", "--task", t2,
                          "--lease", "60", agent="A-test-01")
        self.assert_ok(result, "claim_task",
                       note="v1.13.8: BUDGET_EXCEEDED must not be reachable "
                            "through stale current_tasks bookkeeping")


class LeaseFollowsLivenessTests(ClaimGuardTestCase):
    def test_board_touch_renews_near_expiry_claim(self):
        task = self.create_ready_task("auto renew", "artifacts/auto.md")
        # v1.13.8 trigger: remaining < min(claim_renew_seconds, span/2);
        # lease=10s decays past its half-span after ~6s
        self.assert_ok(self.cli("claim_task.py", "claim", "--task", task,
                                "--lease", "10", agent="A-test-01"),
                       "claim_task")
        time.sleep(6)  # remaining ~4s < span/2 (5s)
        body = self.assert_ok(self.heartbeat("A-test-01"), "publish_event")
        self.assertEqual(body["data"].get("auto_renewed"), [task],
                         msg="v1.13.8: any board touch auto-renews "
                             "near-expiry live claims")
        claim = helpers.read_live_claim(self.home, self.project, task)
        remaining = (helpers.parse_ts(claim["lease_until"])
                     - helpers.now_utc_ts()).total_seconds()
        self.assertGreater(remaining, 300,
                           msg="auto-renew must push the lease well into the "
                               "future (>= 2 renew windows), not just touch it")

    def test_fresh_claim_not_rewritten_at_claim_time(self):
        task = self.create_ready_task("fresh lease", "artifacts/fresh.md")
        body = self.assert_ok(self.cli("claim_task.py", "claim", "--task", task,
                                       "--lease", "1800", agent="A-test-01"),
                              "claim_task")
        self.assertNotIn("auto_renewed", body["data"],
                         msg="a lease granted seconds ago must not be "
                             "rewritten on the spot")

    def test_second_claim_renews_first_lease(self):
        """The exact P1-13.8 shape: claim A, then claim B; A's lease must not
        be left to decay to expiry while the agent is demonstrably alive."""
        t1 = self.create_ready_task("first lease", "artifacts/first.md")
        t2 = self.create_ready_task("second lease", "artifacts/second.md")
        self.assert_ok(self.cli("claim_task.py", "claim", "--task", t1,
                                "--lease", "10", agent="A-test-01"),
                       "claim_task")
        time.sleep(6)  # t1 remaining ~4s < span/2 (5s)
        body = self.assert_ok(self.cli("claim_task.py", "claim", "--task", t2,
                                       "--lease", "600", agent="A-test-01"),
                              "claim_task")
        self.assertEqual(body["data"].get("auto_renewed"), [t1],
                         msg="v1.13.8: ensure_agent (any board touch) must "
                             "renew near-expiry claims — claiming a second "
                             "task must not orphan the first lease")

    def test_healthy_claim_not_renewed_by_heartbeat(self):
        task = self.create_ready_task("healthy lease", "artifacts/healthy.md")
        self.assert_ok(self.cli("claim_task.py", "claim", "--task", task,
                                "--lease", "1800", agent="A-test-01"),
                       "claim_task")
        body = self.assert_ok(self.heartbeat("A-test-01"), "publish_event")
        self.assertNotIn("auto_renewed", body["data"],
                         msg="auto-renew only fires inside the "
                             "claim_renew_seconds window")

    def test_expired_claim_not_revived_by_heartbeat(self):
        task = self.create_ready_task("expired lease", "artifacts/expired.md")
        self.assert_ok(self.cli("claim_task.py", "claim", "--task", task,
                                "--lease", "1", agent="A-test-01"),
                       "claim_task")
        time.sleep(2.5)
        body = self.assert_ok(self.heartbeat("A-test-01"), "publish_event")
        self.assertNotIn("auto_renewed", body["data"],
                         msg="expired claims are takeover decisions, never "
                             "silently revived")
        claim = helpers.read_live_claim(self.home, self.project, task)
        self.assertTrue(helpers.claim_expired(claim))


class HolderStillAliveGuardTests(ClaimGuardTestCase):
    def test_takeover_refused_when_holder_heartbeated_after_expiry(self):
        task = self.create_ready_task("alive holder", "artifacts/alive.md")
        self.assert_ok(self.cli("claim_task.py", "claim", "--task", task,
                                "--lease", "1", agent="A-test-01"),
                       "claim_task")
        time.sleep(2.5)  # expired...
        self.assert_ok(self.heartbeat("A-test-01"), "publish_event")  # ...but alive
        result = self.takeover(task)
        self.assert_failure(result, code="HOLDER_STILL_ALIVE", exit_codes=(3,),
                            note="v1.13.8: expiry + heartbeat-after-expiry "
                                 "means the holder works, not dies")
        claim = helpers.read_live_claim(self.home, self.project, task)
        self.assertEqual(claim.get("agent_id"), "A-test-01")

    def test_force_overrides_holder_still_alive(self):
        task = self.create_ready_task("forced takeover", "artifacts/force.md")
        self.assert_ok(self.cli("claim_task.py", "claim", "--task", task,
                                "--lease", "1", agent="A-test-01"),
                       "claim_task")
        time.sleep(2.5)
        self.assert_ok(self.heartbeat("A-test-01"), "publish_event")
        body = self.assert_ok(self.takeover(task, force=True), "claim_task")
        self.assertEqual(body["data"]["claim"]["agent_id"], "A-test-02")

    def test_takeover_allowed_when_holder_silent_after_expiry(self):
        """The legacy recovery path stays intact: expired + genuinely silent
        holder is takeable without any flag (this is how the P1-13.8 takeover
        itself was, and must remain, legal)."""
        task = self.create_ready_task("silent holder", "artifacts/silent.md")
        self.assert_ok(self.cli("claim_task.py", "claim", "--task", task,
                                "--lease", "1", agent="A-test-01"),
                       "claim_task")
        time.sleep(2.5)
        body = self.assert_ok(self.takeover(task), "claim_task")
        self.assertEqual(body["data"]["claim"]["agent_id"], "A-test-02")
