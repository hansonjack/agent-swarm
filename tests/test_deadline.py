"""A19: deadline three-tier degradation + idle nudge (research notes §9.4/§9.5/§9.6).

Covered contract:
  * no ``policy.deadline_at`` -> every command behaves exactly as before;
  * ``normal`` / ``delivery`` / ``final`` / ``expired`` are derived purely from
    ``policy.deadline_at`` (UTC) with 2700s / 300s tiers (short budgets: 300s);
  * ``final`` + ``expired`` refuse new claims and new tasks with exit 5
    ``BUDGET_EXHAUSTED``; ``delivery`` refuses new tasks with exit 5
    ``PHASE_RESTRICTED`` unless ``--allow-delivery-task`` is passed;
  * an invalid deadline exits 2 ``DEADLINE_INVALID``;
  * ``swarm.py status`` / ``enter`` expose ``data.deadline``; a timed-out
    ``enter`` returns ``data.nudge`` (idle / delivery / final copy);
  * ``swarm.py deadline --set/--clear`` round-trips through PROJECT.json.

No test sleeps: unit tests inject ``now`` into ``swarmlib.deadline_state``; CLI
tests use deadlines that are safely away from a tier boundary (6000/1800/120s)
and, when a long budget is required, backdate ``created_at`` in the test's own
temp project file.
"""
from __future__ import annotations

import importlib
import re
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import helpers
except ImportError:  # direct `python tests/test_deadline.py`
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import helpers

try:
    import test_acceptance
except ImportError:  # direct invocation from tests/
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import test_acceptance


ISO = "%Y-%m-%dT%H:%M:%SZ"
FINAL_ALLOWED = {"submit", "verify", "handoff", "release", "seal"}


def _dt(text):
    return datetime.strptime(text, ISO).replace(tzinfo=timezone.utc)


# ======================================================================================
# unit: swarmlib.deadline_state / deadline_nudge / require_* pure functions
# ======================================================================================

class DeadlineStateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lib = helpers.require_swarmlib()

    def _state(self, created, deadline, now):
        project = {"created_at": created, "policy": {"deadline_at": deadline}}
        return self.lib.deadline_state(project, now=_dt(now))

    def _raises(self, fn, *args):
        with self.assertRaises(self.lib.SwarmError) as caught:
            fn(*args)
        return caught.exception

    def test_undefined_deadline_is_inert(self):
        for project in ({}, {"policy": {}}, {"policy": {"deadline_at": None}}):
            with self.subTest(project=project):
                state = self.lib.deadline_state(project)
                self.assertIs(state["defined"], False)
                self.assertEqual(state["phase"], "normal")
                self.assertEqual(state["remaining_seconds"], 0)
                self.assertIsNone(state["total_seconds"])
                self.assertIsNone(state["deadline_at"])
                self.assertIsInstance(state["notice"], str)
                self.assertTrue(state["notice"])

    def test_long_budget_phase_boundaries(self):
        created = "2026-01-01T00:00:00Z"
        deadline = "2026-01-01T02:00:00Z"  # total budget 7200s (long)
        cases = [
            ("2026-01-01T00:30:00Z", "normal", 5400),
            ("2026-01-01T01:14:59Z", "normal", 2701),
            ("2026-01-01T01:15:00Z", "delivery", 2700),
            ("2026-01-01T01:54:59Z", "delivery", 301),
            ("2026-01-01T01:55:00Z", "final", 300),
            ("2026-01-01T01:59:59Z", "final", 1),
            ("2026-01-01T02:00:00Z", "expired", 0),
            ("2026-01-01T02:00:01Z", "expired", -1),
        ]
        for now, phase, remaining in cases:
            with self.subTest(now=now):
                state = self._state(created, deadline, now)
                self.assertEqual(state["phase"], phase)
                self.assertEqual(state["remaining_seconds"], remaining)
                self.assertEqual(state["total_seconds"], 7200)
                self.assertEqual(state["deadline_at"], deadline)
                self.assertIs(state["defined"], True)
                self.assertIsInstance(state["notice"], str)
                self.assertTrue(state["notice"])

    def test_short_budget_uses_300s_delivery_tier(self):
        created = "2026-01-01T00:00:00Z"
        deadline = "2026-01-01T00:30:00Z"  # total budget 1800s (short)
        state = self._state(created, deadline, "2026-01-01T00:10:00Z")
        self.assertEqual(state["total_seconds"], 1800)
        self.assertEqual(state["remaining_seconds"], 1200)
        self.assertEqual(state["phase"], "normal",
                         msg="short budget delivery tier is 300s, so 1200s left is normal")
        self.assertEqual(self._state(created, deadline,
                                     "2026-01-01T00:29:00Z")["phase"], "final")

    def test_missing_created_at_falls_back_to_long_tier(self):
        project = {"policy": {"deadline_at": "2026-01-01T02:00:00Z"}}
        state = self.lib.deadline_state(project, now=_dt("2026-01-01T01:30:00Z"))
        self.assertIsNone(state["total_seconds"])
        self.assertEqual(state["remaining_seconds"], 1800)
        self.assertEqual(state["phase"], "delivery")

    def test_invalid_deadline_raises_exit_2(self):
        for bad in ("not-a-date", "2026-01-01 02:00:00",
                    "2026-13-40T00:00:00Z", 12345):
            with self.subTest(deadline=bad):
                project = {"created_at": "2026-01-01T00:00:00Z",
                           "policy": {"deadline_at": bad}}
                error = self._raises(self.lib.deadline_state, project)
                self.assertEqual(error.code, "DEADLINE_INVALID")
                self.assertEqual(error.exit_code, helpers.EXIT_USAGE)
                self.assertIn("deadline_at", error.details)

    def test_nudge_kinds_follow_phase(self):
        project = {"created_at": "2026-01-01T00:00:00Z",
                   "policy": {"deadline_at": "2026-01-01T02:00:00Z"}}
        idle = self.lib.deadline_nudge(project, now=_dt("2026-01-01T00:30:00Z"))
        self.assertEqual(idle["kind"], "idle")
        delivery = self.lib.deadline_nudge(project, now=_dt("2026-01-01T01:30:00Z"))
        self.assertEqual(delivery["kind"], "delivery")
        final = self.lib.deadline_nudge(project, now=_dt("2026-01-01T01:58:00Z"))
        self.assertEqual(final["kind"], "final")
        self.assertIn("120", final["text"])
        expired = self.lib.deadline_nudge(project, now=_dt("2026-01-01T02:01:00Z"))
        self.assertEqual(expired["kind"], "final")
        self.assertIn("0", expired["text"])

    def test_require_helpers_map_phases_to_errors(self):
        project = {"created_at": "2026-01-01T00:00:00Z",
                   "policy": {"deadline_at": "2026-01-01T02:00:00Z"}}
        final_now = _dt("2026-01-01T01:58:00Z")
        error = self._raises(self.lib.require_deadline_allows_claim,
                             project, final_now)
        self.assertEqual(error.code, "BUDGET_EXHAUSTED")
        self.assertEqual(error.exit_code, helpers.EXIT_POLICY)
        self.assertEqual(error.details["phase"], "final")
        self.assertEqual(set(error.details["allowed"]), FINAL_ALLOWED)
        # final cannot be bypassed by --allow-delivery-task
        error = self._raises(self.lib.require_deadline_allows_create,
                             project, True, final_now)
        self.assertEqual(error.code, "BUDGET_EXHAUSTED")
        # delivery: claim allowed, create refused by default then allowed
        delivery_now = _dt("2026-01-01T01:30:00Z")
        state = self.lib.require_deadline_allows_claim(project, delivery_now)
        self.assertEqual(state["phase"], "delivery")
        error = self._raises(self.lib.require_deadline_allows_create,
                             project, False, delivery_now)
        self.assertEqual(error.code, "PHASE_RESTRICTED")
        self.assertEqual(error.exit_code, helpers.EXIT_POLICY)
        self.assertEqual(error.details["phase"], "delivery")
        allowed = self.lib.require_deadline_allows_create(project, True,
                                                          delivery_now)
        self.assertEqual(allowed["phase"], "delivery")


# ======================================================================================
# CLI: hard rules, no-deadline zero regression, deadline round-trip
# ======================================================================================

class DeadlineCLITests(test_acceptance.SwarmCLITestCase):
    GOAL = "A19 deadline tiers: normal, delivery, final and expired."

    def setUp(self):
        super().setUp()
        self.create_project()

    # -- helpers -----------------------------------------------------------------------
    def deadline_in(self, seconds):
        return helpers.utc_ts(helpers.now_utc() + timedelta(seconds=seconds))

    def update_deadline(self, value, expect_ok=True):
        result = self.cli("discover_project.py", "update", "--deadline", value)
        if not expect_ok:
            return result
        body = self.assert_ok(result, "discover_project")
        self.assertEqual(body["data"]["changes"]["deadline_at"]["to"], value)
        return body

    def project_path(self):
        return helpers.project_dir(self.home, self.project) / "PROJECT.json"

    def project_policy(self):
        return helpers.read_project(self.home, self.project).get("policy") or {}

    def backdate_project(self, seconds):
        """Make the total budget long (created_at older) to reach ``delivery``."""
        project = helpers.read_project(self.home, self.project)
        project["created_at"] = helpers.utc_ts(
            _dt(project["created_at"]) - timedelta(seconds=seconds))
        self.write_json(self.project_path(), project)

    def write_deadline_direct(self, value):
        project = helpers.read_project(self.home, self.project)
        policy = dict(project.get("policy") or {})
        policy["deadline_at"] = value
        project["policy"] = policy
        self.write_json(self.project_path(), project)

    def create_task(self, *, ready=False, allow_delivery=False, dedup_mode=None,
                    agent=None, expect_failure=False, stem="task", **overrides):
        title = overrides.get("title") or self.DEFAULT_TASK["title"]
        if "outputs" not in overrides:
            slug = re.sub(r"[^a-z0-9]+", "-", str(title).lower()).strip("-") or "task"
            overrides["outputs"] = ["artifacts/%s.md" % slug]
        if "objective" not in overrides:
            overrides["objective"] = ("Produce the verified artifact described "
                                      "by this task: %s." % title)
        draft_path = self.write_json(self.next_draft_path(stem),
                                     self.task_draft(**overrides))
        args = ["create", "--file", str(draft_path)]
        if ready:
            args.append("--ready")
        if dedup_mode:
            args += ["--dedup-mode", dedup_mode]
        if allow_delivery:
            args.append("--allow-delivery-task")
        result = self.cli("validate_task.py", *args, agent=agent)
        if expect_failure:
            return result
        body = self.assert_ok(result, "validate_task")
        task_id = helpers.find_first_key(body, "task_id")
        self.assertIsNotNone(task_id)
        return task_id

    def enter_ok(self, *extra, agent=None):
        result = self.cli("discover_project.py", "enter",
                          "--goal-text", self.GOAL,
                          "--capabilities", "implementation,testing",
                          *extra, project=False, agent=agent)
        return self.assert_ok(result, "discover_project")

    def status_row(self):
        body = self.assert_ok(self.cli("swarm.py", "status"), "swarm")
        rows = body["data"]["projects"]
        self.assertEqual(len(rows), 1)
        return rows[0]

    def swarm_deadline(self, *args):
        return self.cli("swarm.py", "deadline", *args)

    # -- 1. no deadline = zero behavior change -----------------------------------------
    def test_no_deadline_keeps_existing_behavior(self):
        self.assertNotIn("deadline_at", self.project_policy())
        task = self.create_task(ready=True)
        self.claim_ok(task)
        self.assertEqual(
            helpers.read_task(self.home, self.project, task).get("status"), "claimed")

        row = self.status_row()
        self.assertIs(row["deadline"]["defined"], False)
        self.assertEqual(row["deadline"]["phase"], "normal")

        # A ready task exists but the agent does not claim it -> wait_status=timeout
        self.create_task(title="Idle probe task", type="testing",
                         required_capabilities=["testing"], priority=40,
                         ready=True, dedup_mode="off", stem="probe")
        data = self.enter_ok()["data"]
        self.assertEqual(data["wait_status"], "timeout")
        self.assertIs(data["deadline"]["defined"], False)
        nudge = data["nudge"]
        self.assertEqual(nudge["kind"], "idle")
        self.assertIsInstance(nudge["since_seconds"], int)
        self.assertGreaterEqual(nudge["since_seconds"], 0)
        self.assertIn("不要空转", nudge["text"])

    # -- 2. update --deadline writes policy and enter reports it -----------------------
    def test_update_deadline_then_status_and_enter_expose_it(self):
        value = self.deadline_in(5400)
        self.update_deadline(value)
        self.assertEqual(self.project_policy()["deadline_at"], value)

        row = self.status_row()
        self.assertIs(row["deadline"]["defined"], True)
        self.assertEqual(row["deadline"]["phase"], "normal")
        self.assertEqual(row["deadline"]["deadline_at"], value)

        self.create_task(title="Normal phase probe", type="implementation",
                         ready=True, dedup_mode="off", stem="normal")
        data = self.enter_ok()["data"]
        self.assertEqual(data["wait_status"], "timeout")
        self.assertEqual(data["deadline"]["phase"], "normal")
        self.assertEqual(data["nudge"]["kind"], "idle")

    def test_short_budget_cli_phase_stays_normal(self):
        # created_at is now, so total <= 2700s: the delivery tier is 300s and
        # 1800s remaining is still normal (a long budget would say delivery).
        self.update_deadline(self.deadline_in(1800))
        row = self.status_row()
        self.assertEqual(row["deadline"]["phase"], "normal")
        self.assertLessEqual(row["deadline"]["total_seconds"], 2700)

    # -- 3. invalid deadline -----------------------------------------------------------
    def test_update_deadline_invalid_exits_2(self):
        result = self.update_deadline("not-a-date", expect_ok=False)
        self.assert_failure(result, code="DEADLINE_INVALID",
                            exit_code=helpers.EXIT_USAGE)
        self.assertNotIn("deadline_at", self.project_policy())

    def test_swarm_deadline_set_invalid_exits_2(self):
        result = self.swarm_deadline("--set", "2026-13-40T00:00:00Z")
        self.assert_failure(result, code="DEADLINE_INVALID",
                            exit_code=helpers.EXIT_USAGE)
        self.assertNotIn("deadline_at", self.project_policy())

    def test_invalid_stored_deadline_blocks_claim_and_create(self):
        task = self.create_task(ready=True)
        self.write_deadline_direct("not-a-date")
        claim = self.claim(task)
        self.assert_failure(claim, code="DEADLINE_INVALID",
                            exit_code=helpers.EXIT_USAGE)
        create = self.create_task(title="Invalid stored deadline task",
                                  dedup_mode="off", expect_failure=True, stem="bad")
        self.assert_failure(create, code="DEADLINE_INVALID",
                            exit_code=helpers.EXIT_USAGE)

    # -- 4. final tier hard rules ------------------------------------------------------
    def test_final_refuses_claim_create_and_start_but_release_works(self):
        task = self.create_task(ready=True)
        self.claim_ok(task)
        other = self.create_task(title="Final gate second task", type="testing",
                                 ready=True, dedup_mode="off", stem="second")
        self.update_deadline(self.deadline_in(120))
        self.assertEqual(self.status_row()["deadline"]["phase"], "final")

        claim = self.claim(other)
        self.assert_failure(claim, code="BUDGET_EXHAUSTED",
                            exit_code=helpers.EXIT_POLICY)
        details = claim.parse()["error"]["details"]
        self.assertEqual(details["phase"], "final")
        self.assertEqual(set(details["allowed"]), FINAL_ALLOWED)

        create = self.create_task(title="Final create must fail", dedup_mode="off",
                                  expect_failure=True, stem="final")
        self.assert_failure(create, code="BUDGET_EXHAUSTED",
                            exit_code=helpers.EXIT_POLICY)

        start = self.cli("claim_task.py", "start", "--task", task)
        self.assert_failure(start, code="BUDGET_EXHAUSTED",
                            exit_code=helpers.EXIT_POLICY)

        self.assert_ok(self.release(task, "final tier: stop new work, save state"),
                       "claim_task")
        self.assert_ok(self.cli("claim_task.py", "status", "--task", task),
                       "claim_task")

    # -- 5. delivery tier hard rules ---------------------------------------------------
    def test_delivery_restricts_create_until_allow_flag(self):
        self.backdate_project(7200)  # total budget now >> 45min -> long tier
        self.update_deadline(self.deadline_in(1800))
        self.assertEqual(self.status_row()["deadline"]["phase"], "delivery")

        blocked = self.create_task(title="Delivery gated task", dedup_mode="off",
                                   expect_failure=True, stem="gated")
        self.assert_failure(blocked, code="PHASE_RESTRICTED",
                            exit_code=helpers.EXIT_POLICY)
        details = blocked.parse()["error"]["details"]
        self.assertEqual(details["phase"], "delivery")

        allowed = self.create_task(title="Delivery integration task",
                                   type="integration", ready=True,
                                   allow_delivery=True, dedup_mode="off",
                                   stem="allowed")
        self.assertRegex(allowed, helpers.TASK_ID_RE)
        self.claim_ok(allowed)

    # -- 6. expired tier ---------------------------------------------------------------
    def test_expired_refuses_claim_and_create(self):
        task = self.create_task(ready=True)
        self.update_deadline(self.deadline_in(-60))
        row = self.status_row()
        self.assertEqual(row["deadline"]["phase"], "expired")
        self.assertLessEqual(row["deadline"]["remaining_seconds"], 0)

        claim = self.claim(task)
        self.assert_failure(claim, code="BUDGET_EXHAUSTED",
                            exit_code=helpers.EXIT_POLICY)
        create = self.create_task(title="Expired create must fail",
                                  dedup_mode="off", expect_failure=True,
                                  stem="expired")
        self.assert_failure(create, code="BUDGET_EXHAUSTED",
                            exit_code=helpers.EXIT_POLICY)

    # -- 7. swarm.py deadline --set/--clear round-trip ---------------------------------
    def test_swarm_deadline_set_clear_roundtrip(self):
        read = self.assert_ok(self.swarm_deadline(), "swarm")
        self.assertIs(read["data"]["deadline"]["defined"], False)
        pdir = self.project_dir()
        before = helpers.count_events(pdir, "project.updated")

        value = self.deadline_in(5400)
        set_body = self.assert_ok(self.swarm_deadline("--set", value), "swarm")
        self.assertIs(set_body["data"]["changed"], True)
        self.assertEqual(set_body["data"]["deadline"]["deadline_at"], value)
        self.assertEqual(set_body["data"]["deadline"]["phase"], "normal")
        self.assertEqual(self.project_policy()["deadline_at"], value)
        self.assertEqual(helpers.count_events(pdir, "project.updated"), before + 1)
        self.assertEqual(self.status_row()["deadline"]["deadline_at"], value)

        clear_body = self.assert_ok(self.swarm_deadline("--clear"), "swarm")
        self.assertIs(clear_body["data"]["changed"], True)
        self.assertIs(clear_body["data"]["deadline"]["defined"], False)
        self.assertNotIn("deadline_at", self.project_policy())
        self.assertEqual(helpers.count_events(pdir, "project.updated"), before + 2)

        read_again = self.assert_ok(self.swarm_deadline(), "swarm")
        self.assertIs(read_again["data"]["deadline"]["defined"], False)


# ======================================================================================
# audit hardening that landed with task-5 (current-audit.md P0-2 / P1-4 / P1-5 / P2-3)
#
# These regression tests live here because tests/test_deadline.py is the only test
# file in this task's write scope; each class names the audit item it pins down.
# ======================================================================================

class ConcurrencyHardeningTests(test_acceptance.SwarmCLITestCase):
    """P0-2: the concurrency check + current_tasks update happen inside the lock."""

    GOAL = "A19 hardening: concurrent claims must respect max_concurrency."

    def setUp(self):
        super().setUp()
        self.create_project()

    def agent_doc(self, agent=None):
        path = (helpers.project_dir(self.home, self.project) / "agents"
                / ("%s.json" % (agent or self.AGENT)))
        return helpers.read_json_file(path)

    def enter_data(self, *args, agent=None):
        result = self.cli("discover_project.py", "enter",
                          "--goal-text", self.GOAL,
                          "--capabilities", "implementation,testing",
                          *args, project=False, agent=agent)
        return self.assert_ok(result, "discover_project")["data"]

    def test_concurrent_claims_respect_max_concurrency(self):
        self.enter_data("--max-concurrency", "1")
        self.assertEqual(self.agent_doc()["max_concurrency"], 1)
        task_one = self.create_task(title="Race task one", ready=True,
                                    dedup_mode="off", stem="race1")
        task_two = self.create_task(title="Race task two", ready=True,
                                    dedup_mode="off", stem="race2")
        proc_one, argv_one = self.popen("claim_task.py", "claim",
                                        "--task", task_one, "--lease", "60")
        proc_two, argv_two = self.popen("claim_task.py", "claim",
                                        "--task", task_two, "--lease", "60")
        results = [self.finish(proc_one, argv_one),
                   self.finish(proc_two, argv_two)]
        codes = sorted(result.returncode for result in results)
        self.assertEqual(
            codes, [0, helpers.EXIT_POLICY],
            msg="P0-2: same-agent concurrent claims at max_concurrency=1 must "
                "yield exactly one success and one BUDGET_EXCEEDED\n%s"
                % "\n---\n".join(result.describe() for result in results))
        winner = next(result for result in results if result.returncode == 0)
        loser = next(result for result in results if result.returncode != 0)
        self.assert_ok(winner, "claim_task")
        self.assert_failure(loser, code="BUDGET_EXCEEDED",
                            exit_code=helpers.EXIT_POLICY)
        doc = self.agent_doc()
        self.assertLessEqual(len(doc.get("current_tasks") or []), 1,
                             msg="P0-2: current_tasks may not exceed max_concurrency")
        self.assertEqual(len(helpers.live_claim_files(self.home, self.project)), 1,
                         msg="P0-2: the losing claim file must be rolled back")
        statuses = [helpers.read_task(self.home, self.project, task).get("status")
                    for task in (task_one, task_two)]
        self.assertEqual(sorted(statuses), ["claimed", "ready"],
                         msg="P0-2: exactly one task is claimed, the other stays ready")


class EnterHardeningTests(test_acceptance.SwarmCLITestCase):
    """P1-4 re-entry capacity + P1-5 follow heartbeat last_seen."""

    GOAL = "A19 hardening: enter re-entry keeps capacity and follows stay fresh."

    def setUp(self):
        super().setUp()
        self.create_project()

    def agent_doc(self, agent=None):
        path = (helpers.project_dir(self.home, self.project) / "agents"
                / ("%s.json" % (agent or self.AGENT)))
        return helpers.read_json_file(path)

    def enter_data(self, *args, agent=None):
        result = self.cli("discover_project.py", "enter",
                          "--goal-text", self.GOAL,
                          "--capabilities", "implementation,testing",
                          *args, project=False, agent=agent)
        return self.assert_ok(result, "discover_project")["data"]

    def test_reentry_keeps_max_concurrency(self):
        self.enter_data("--max-concurrency", "2")
        self.assertEqual(self.agent_doc()["max_concurrency"], 2)
        self.enter_data()  # the documented re-entry command has no flag
        self.assertEqual(self.agent_doc()["max_concurrency"], 2,
                         msg="P1-4: re-entry must not silently downgrade capacity")
        self.enter_data("--max-concurrency", "1")
        self.assertEqual(self.agent_doc()["max_concurrency"], 1,
                         msg="P1-4: an explicit --max-concurrency still applies")
        self.enter_data("--role", "worker", agent="A-test-01-w1")
        self.assertEqual(self.agent_doc("A-test-01-w1")["max_concurrency"], 1,
                         msg="P1-4: workers still default to max_concurrency=1")

    def test_follow_heartbeat_refreshes_last_seen(self):
        self.enter_data()
        lib = helpers.require_swarmlib()
        project_id = self.project
        pdir = helpers.project_dir(self.home, project_id)
        agent_path = pdir / "agents" / ("%s.json" % self.AGENT)
        doc = helpers.read_json_file(agent_path)
        doc["last_seen"] = helpers.ts_seconds_ago(3600)
        self.write_json(agent_path, doc)
        config = lib.load_config(self.home)
        self.assertIs(lib.agent_is_stale(helpers.read_json_file(agent_path), config),
                      True, msg="P1-5 test bug: the agent should start out stale")
        discover_mod = importlib.import_module("discover_project")

        class _Ctx(object):
            client = "other"
            session_id = "sess-hardening"

        discover_mod._enter_follow_heartbeat(pdir, project_id, self.AGENT,
                                             _Ctx(), config)
        after = helpers.read_json_file(agent_path)
        self.assertNotEqual(after["last_seen"], doc["last_seen"],
                            msg="P1-5: follow heartbeat must refresh last_seen")
        self.assertIs(lib.agent_is_stale(after, config), False,
                      msg="P1-5: a following agent must not be reported stale")


class DoctorHardeningTests(test_acceptance.SwarmCLITestCase):
    """P2-3: doctor must report a missing/unwritable home instead of all-green."""

    def test_doctor_missing_home_is_a_failure(self):
        missing = self.home / "definitely-missing-home"
        result = self.cli("swarm.py", "doctor", project=False, home=missing)
        body = self.assert_failure(result, code="DOCTOR_FAILED",
                                   exit_code=helpers.EXIT_USAGE)
        checks = {item["name"]: item
                  for item in body["error"]["details"]["checks"]}
        self.assertIs(checks["home_exists"]["ok"], False,
                      msg="P2-3: home_exists must be false for a missing home")
        self.assertIs(checks["writable"]["ok"], False,
                      msg="P2-3: writable must be false for a missing home")


if __name__ == "__main__":
    unittest.main(verbosity=2)
