"""v1.5 atomicity + gate-claim tests.

Covers the user-reported root cause: a task must be atomic before it is
published, a claimed large task must be split rather than done in one go, and
human-review / approval gates are ordinary but *atomically claimed* tasks that
one agent owns (so only one client asks the user).

Run from the skill root:

    python -m unittest discover -s tests -p "test_atomicity.py" -v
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


class AtomicityTestCase(helpers.SwarmTestCase):
    def setUp(self):
        super().setUp()
        self.project = None
        self.assert_ok(self.cli("init_swarm.py", "init", project=False), "init_swarm")
        body = self.assert_ok(
            self.cli("discover_project.py", "create", "--name", "Atomicity Project",
                     "--goal-statement", "only atomic tasks may enter the swarm",
                     project=False),
            "discover_project")
        self.project = helpers.find_first_key(body, "project_id")
        self.assertIsNotNone(self.project)
        for agent in (self.AGENT, "A-test-02"):
            self.assert_ok(self.cli("discover_project.py", "join", "--capabilities",
                                    "implementation,verification,operations"),
                           "discover_project")

    # -- helpers ---------------------------------------------------------------------

    def base_task(self, **overrides):
        draft = {
            "title": "Do one atomic thing",
            "type": "implementation",
            "objective": "produce artifacts/report.md with the verified result",
            "inputs": [],
            "outputs": ["artifacts/report.md"],
            "dependencies": [],
            "acceptance_criteria": ["artifacts/report.md exists and was verified"],
            "required_capabilities": ["implementation"],
            "estimated_cost": 2,
            "priority": 50,
            "benefit": 50,
            "risk_level": "low",
        }
        draft.update(overrides)
        return draft

    def create(self, draft=None, *, extra=(), expect_ok=True, dedup="off",
               agent=None):
        path = self.write_json(self.next_draft_path("task"), draft or self.base_task())
        args = ["create", "--file", str(path), "--dedup-mode", dedup,
                "--ready"] + list(extra)
        result = self.cli("validate_task.py", *args, agent=agent)
        if not expect_ok:
            return result
        body = self.assert_ok(result, "validate_task")
        return body["data"]["task"]["task_id"]

    def read_task(self, task_id):
        return helpers.read_task(self.home, self.project, task_id)

    def claim(self, task_id, *, agent=None, expect_ok=True):
        result = self.cli("claim_task.py", "claim", "--task", task_id,
                          agent=agent)
        if not expect_ok:
            return result
        body = self.assert_ok(result, "claim_task")
        return body

    def claim_files(self):
        return helpers.live_claim_files(self.home, self.project)

    def start(self, task_id, *, extra=(), expect_ok=True):
        result = self.cli("claim_task.py", "start", "--task", task_id, *extra)
        if not expect_ok:
            return result
        return self.assert_ok(result, "claim_task")

    def split(self, parent, children, *, expect_ok=True, agent=None):
        path = self.write_json(self.next_draft_path("children"), children)
        result = self.cli("validate_task.py", "split", "--task", parent,
                          "--file", str(path), agent=agent)
        if not expect_ok:
            return result
        return self.assert_ok(result, "validate_task")

    # -- atomicity gate on create/update ---------------------------------------------

    def test_create_rejects_too_many_acceptance_criteria(self):
        result = self.create(self.base_task(
            acceptance_criteria=["criterion %d" % i for i in range(7)]),
            expect_ok=False)
        body = self.assert_failure(result, code="NON_ATOMIC_TASK", exit_codes=(2,),
                                   note="v1.5: >6 criteria is not atomic")
        problems = body["error"]["details"]["problems"]
        self.assertTrue(any("acceptance_criteria" in p for p in problems))

    def test_create_rejects_oversized_and_chained_tasks(self):
        for overrides, marker in [
            ({"estimated_cost": 9}, "estimated_cost"),
            ({"outputs": ["a.md", "b.md", "c.md", "d.md", "e.md"]}, "outputs"),
            ({"objective": "先做素材裁剪，然后渲染成片"}, "chains"),
        ]:
            result = self.create(self.base_task(**overrides), expect_ok=False)
            body = self.assert_failure(result, code="NON_ATOMIC_TASK",
                                       exit_codes=(2,))
            self.assertIn(marker, json.dumps(body["error"]["details"],
                                             ensure_ascii=False).lower())

    def test_allow_non_atomic_requires_reason_and_records_it(self):
        no_reason = self.create(self.base_task(estimated_cost=9),
                                extra=["--allow-non-atomic"], expect_ok=False)
        self.assert_failure(no_reason, code="USAGE", exit_codes=(2,))
        task = self.create(self.base_task(estimated_cost=9),
                           extra=["--allow-non-atomic", "--reason", "user asked for one big task"])
        self.assertIn("non-atomic override", self.read_task(task).get("notes") or "")
        events = helpers.read_events(helpers.project_dir(self.home, self.project))
        created = [e for e in events if e.get("type") == "task.created"
                   and e.get("task_id") == task]
        self.assertEqual(len(created), 1)
        self.assertIn("non_atomic_override", created[0].get("details") or {})

    def test_update_may_not_introduce_a_non_atomic_task(self):
        task = self.create()
        patch = self.write_json(self.next_draft_path("patch"),
                                {"acceptance_criteria": ["x%d" % i for i in range(7)]})
        result = self.cli("validate_task.py", "update", "--task", task,
                          "--file", str(patch), "--expect-version", "1")
        self.assert_failure(result, code="NON_ATOMIC_TASK", exit_codes=(2,))

    # -- claim of approval gates -----------------------------------------------------

    def gate_task(self):
        task = self.create(self.base_task(
            title="Human review gate", type="operations",
            risk_level="high", required_capabilities=["operations"]))
        self.assertEqual(self.read_task(task).get("status"), "needs_approval")
        return task

    def test_approval_gate_is_claimable_and_has_one_owner(self):
        task = self.gate_task()
        self.claim(task)
        doc = self.read_task(task)
        self.assertEqual(doc.get("status"), "needs_approval",
                         msg="claiming a gate keeps needs_approval")
        self.assertIsNotNone(doc.get("claim"))
        self.assertEqual(self.read_task(task)["claim"]["agent_id"], self.AGENT)
        second = self.claim(task, agent="A-test-02", expect_ok=False)
        self.assert_failure(second, code="CLAIM_TAKEN", exit_codes=(3,),
                            note="v1.5: one agent owns the approval gate")

    def test_release_restores_needs_approval(self):
        task = self.gate_task()
        self.claim(task)
        released = self.assert_ok(
            self.cli("claim_task.py", "release", "--task", task,
                     "--reason", "hand back"), "claim_task")
        self.assertEqual(released["data"]["to"], "needs_approval")
        self.assertEqual(self.read_task(task).get("status"), "needs_approval")
        self.assertIsNone(self.read_task(task).get("claim"))

    # -- split ------------------------------------------------------------------------

    def test_split_creates_atomic_children_and_frees_the_parent(self):
        parent = self.create(self.base_task(
            title="Produce and publish the video",
            objective="生产并发布视频", estimated_cost=9),
            extra=["--allow-non-atomic", "--reason", "user wants one pipeline task"])
        self.claim(parent)
        children = [
            self.base_task(title="Render the video", objective="render only",
                           outputs=["artifacts/video.mp4"]),
            self.base_task(title="Publish the video", objective="publish only",
                           outputs=["artifacts/publish.md"],
                           acceptance_criteria=["publish receipt exists at artifacts/publish.md"]),
        ]
        body = self.split(parent, children)
        child_ids = [row["task_id"] for row in body["data"]["children"]]
        self.assertEqual(len(child_ids), 2)
        parent_doc = self.read_task(parent)
        self.assertEqual(parent_doc.get("status"), "blocked")
        self.assertIn(child_ids[0], parent_doc.get("notes") or "")
        self.assertIsNone(parent_doc.get("claim"))
        for child_id in child_ids:
            child = self.read_task(child_id)
            self.assertEqual(child.get("parent_task_id"), parent)
            self.assertEqual(child.get("status"), "ready")
        self.assertEqual(self.claim_files(), [],
                         msg="the parent claim must be released by split")

    def test_split_requires_the_parent_claim(self):
        parent = self.create()
        result = self.split(parent, [self.base_task(title="Child")], expect_ok=False)
        self.assert_failure(result, code="LEASE_LOST", exit_codes=(3,))

    def test_split_refuses_non_atomic_children(self):
        parent = self.create()
        self.claim(parent)
        result = self.split(parent, [self.base_task(estimated_cost=9)],
                            expect_ok=False)
        self.assert_failure(result, code="NON_ATOMIC_TASK", exit_codes=(2,))
        self.assertEqual(self.read_task(parent).get("status"), "claimed")
        self.assertEqual(len(list(helpers.project_dir(self.home, self.project)
                                  .glob("board/tasks/T-*.json"))), 1,
                         msg="a rejected split must not create children")

    # -- start guard -------------------------------------------------------------------

    def test_start_refuses_non_atomic_tasks_until_split_or_forced(self):
        task = self.create(self.base_task(estimated_cost=9),
                           extra=["--allow-non-atomic", "--reason", "legacy big task"])
        self.claim(task)
        refused = self.start(task, expect_ok=False)
        self.assert_failure(refused, code="TASK_NOT_ATOMIC", exit_codes=(2,))
        forced = self.start(task, extra=["--allow-non-atomic"])
        self.assertEqual(forced["data"]["to"], "in_progress")


if __name__ == "__main__":  # pragma: no cover
    unittest.main(verbosity=2)
