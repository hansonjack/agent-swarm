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
import time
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
        self.lib = helpers.require_swarmlib()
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
        # F13: the policy bypass needs an audit trail (--reason).
        no_reason = self.start(task, extra=["--allow-non-atomic"], expect_ok=False)
        self.assert_failure(no_reason, code="USAGE", exit_codes=(2,),
                            note="F13: --allow-non-atomic without --reason is refused")
        forced = self.start(task, extra=["--allow-non-atomic",
                                         "--reason", "user asked for one big task"])
        self.assertEqual(forced["data"]["to"], "in_progress")
        self.assertEqual(forced["data"]["non_atomic_override"],
                         "user asked for one big task")
        self.assertIn("non-atomic override (start)",
                      self.read_task(task).get("notes") or "")
        events = [event for event in
                  helpers.read_events(helpers.project_dir(self.home, self.project))
                  if event.get("type") == "task.updated"
                  and event.get("task_id") == task]
        self.assertTrue(any("non_atomic_override" in (event.get("details") or {})
                            for event in events),
                        msg="F13: the start override must be audited in the event")

    # -- F12: chain wording heuristic --------------------------------------------------

    def test_chain_wording_forms_are_detected_consistently(self):
        chained = (
            "先做素材裁剪，然后渲染成片",     # existing marker
            "第一步做素材裁剪，第二步渲染成片",  # numbered Chinese steps
            "Do the render then publish it",    # English "then"
            "先做素材裁剪之后渲染成片",       # 之后
            "Do the render;Do the publish",     # no-space semicolon (F12)
        )
        for index, objective in enumerate(chained):
            with self.subTest(objective=objective):
                result = self.create(
                    self.base_task(title="Chain probe %d" % index,
                                   objective=objective,
                                   outputs=["artifacts/chain-%d.md" % index]),
                    expect_ok=False)
                self.assert_failure(
                    result, code="NON_ATOMIC_TASK", exit_codes=(2,),
                    note="F12: %r must be detected as a multi-step task"
                         % objective)
        # Control (F12): "同时" alone is a legitimate one-step task wording and
        # must no longer be a false positive — including at the start gate, which
        # must use the same detector as create/update/lint.
        task = self.create(self.base_task(
            title="Render and publish together",
            objective="同时完成素材裁剪与视频渲染",
            outputs=["artifacts/together.md"]))
        self.assertRegex(task, helpers.TASK_ID_RE)
        self.claim(task)
        started = self.start(task)
        self.assertEqual(started["data"]["to"], "in_progress")

    # -- F7: dedup is not escapable with self-wording ----------------------------------

    def test_verify_wording_does_not_escape_strict_dedup(self):
        base = self.base_task(
            title="Produce the release report",
            objective="Produce the release report artifact.",
            outputs=["artifacts/release-report.md"],
            acceptance_criteria=["artifacts/release-report.md exists"])
        first = self.create(base, dedup="strict")
        self.assertRegex(first, helpers.TASK_ID_RE)
        # A copy that merely *says* "independent verification" in its title is
        # still a duplicate unless it is a real verification task (F7).
        copy = dict(base)
        copy["title"] = "Independent verification: produce the release report"
        escaped = self.create(copy, dedup="strict", expect_ok=False)
        self.assert_failure(escaped, code="DUPLICATE_TASK", exit_codes=(3,),
                            note="F7: self-wording must not bypass strict dedup")
        # Control: a genuine verification task anchored to the candidate output
        # keeps the independent_verification exemption.
        verify = dict(base)
        verify.update({
            "title": "Independent verification of the release report",
            "type": "verification",
            "required_capabilities": ["verification"],
            "outputs": ["artifacts/release-report.md",
                        "artifacts/release-verification.md"],
            "acceptance_criteria": ["artifacts/release-verification.md exists"],
        })
        verified = self.create(verify, dedup="strict")
        self.assertRegex(verified, helpers.TASK_ID_RE)
        self.assertEqual(self.read_task(verified).get("dedup", {}).get("relation"),
                         "independent_verification")

    def test_concurrent_identical_creates_publish_exactly_one(self):
        draft = self.base_task(
            title="Publish exactly one release report",
            objective="Produce artifacts/release-once.md exactly once.",
            outputs=["artifacts/release-once.md"],
            acceptance_criteria=["artifacts/release-once.md exists"])
        path_one = self.write_json(self.next_draft_path("task"), draft)
        path_two = self.write_json(self.next_draft_path("task"), draft)
        proc_one, argv_one = self.popen(
            "validate_task.py", "create", "--file", str(path_one),
            "--dedup-mode", "strict", "--ready")
        proc_two, argv_two = self.popen(
            "validate_task.py", "create", "--file", str(path_two),
            "--dedup-mode", "strict", "--ready")
        results = [self.finish(proc_one, argv_one),
                   self.finish(proc_two, argv_two)]
        codes = sorted(result.returncode for result in results)
        self.assertEqual(codes, [0, 3],
                         msg="F7: concurrent identical creates -> one created, "
                             "one DUPLICATE_TASK; got %r"
                             % [result.describe() for result in results])
        duplicate = results[0 if results[0].returncode == 3 else 1]
        self.assert_failure(duplicate, code="DUPLICATE_TASK", exit_codes=(3,))
        task_files = sorted((helpers.project_dir(self.home, self.project)
                             / "board" / "tasks").glob("T-*.json"))
        self.assertEqual(len(task_files), 1,
                         msg="F7: the in-lock dedup re-check must publish only one task")

    # -- F4: split shares the parent task lock ----------------------------------------

    def test_split_waits_for_the_parent_task_lock(self):
        parent = self.create(self.base_task(
            title="Produce and publish the video",
            objective="生产并发布视频", estimated_cost=9),
            extra=["--allow-non-atomic", "--reason", "user wants one pipeline task"])
        self.claim(parent)
        children = [self.base_task(title="Render the video",
                                   outputs=["artifacts/video.mp4"])]
        path = self.write_json(self.next_draft_path("children"), children)
        pdir = helpers.project_dir(self.home, self.project)
        with self.lib.lock(pdir, "task-%s" % parent, timeout=30,
                           stale_seconds=120):
            proc, argv = self.popen("validate_task.py", "split", "--task",
                                    parent, "--file", str(path))
            time.sleep(1.5)
            self.assertEqual(
                len(sorted((pdir / "board" / "tasks").glob("T-*.json"))), 1,
                msg="F4: split must not publish children while the parent task "
                    "lock is held elsewhere")
        body = self.assert_ok(self.finish(proc, argv), "validate_task")
        self.assertEqual(len(body["data"]["children"]), 1)
        self.assertEqual(self.read_task(parent).get("status"), "blocked")

    def test_split_parent_cas_failure_publishes_no_children(self):
        parent = self.create(self.base_task(
            title="Produce and publish the video again",
            objective="生产并发布视频", estimated_cost=9),
            extra=["--allow-non-atomic", "--reason", "user wants one pipeline task"])
        self.claim(parent)
        children = [self.base_task(title="Render the second video",
                                   outputs=["artifacts/video2.mp4"])]
        path = self.write_json(self.next_draft_path("children"), children)
        pdir = helpers.project_dir(self.home, self.project)
        with self.lib.lock(pdir, "task-%s" % parent, timeout=30,
                           stale_seconds=120):
            proc, argv = self.popen("validate_task.py", "split", "--task",
                                    parent, "--file", str(path))
            time.sleep(1.5)
            # Bump the parent version while split waits: its in-lock CAS must fail
            # and any children it published must be rolled back (F4).
            task_path = self.lib.task_path(pdir, parent)
            doc = self.lib.read_json(task_path)
            doc["notes"] = (doc.get("notes") or "") + "\nconcurrent edit"
            self.lib.write_json_versioned(task_path, doc, doc.get("version"))
        result = self.finish(proc, argv)
        self.assert_failure(result, code="VERSION_CONFLICT", exit_codes=(3,),
                            note="F4: parent CAS is re-checked inside the task lock")
        task_files = sorted((pdir / "board" / "tasks").glob("T-*.json"))
        self.assertEqual(len(task_files), 1,
                         msg="F4: a failed parent CAS must not leave children on "
                             "the market")
        self.assertEqual(self.read_task(parent).get("status"), "claimed")


if __name__ == "__main__":  # pragma: no cover
    unittest.main(verbosity=2)
