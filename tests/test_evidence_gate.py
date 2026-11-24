"""Evidence-quality gate tests for validate_delivery.py.

Adapted from Agensh ``board-service/verifier.py`` (microsoft/Agensh): a
delivery whose acceptance evidence is empty, a placeholder ("TBD", "pending",
"N/A", "-", "未验证") or hedged ("should work", "看起来没问题") is a claim, not
proof.  The engine must reject it with ``EVIDENCE_INVALID`` (exit 2) and write
nothing, while accepting evidence with a concrete anchor (path, #L, :: symbol,
sha256, exit code, test command).

Run from the skill root::

    python -m unittest discover -s tests -p "test_evidence_gate.py" -v
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

try:
    import helpers
except ImportError:  # pragma: no cover - direct `python tests/test_evidence_gate.py`
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import helpers

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import swarmlib as lib


ALL_CAPS = "research,design,implementation,testing,integration,verification,documentation,operations"


class EvidenceGateTests(helpers.SwarmTestCase):
    """One initialized temp swarm home per test; every assertion goes through the CLI."""

    CRITERIA = ("artifact exists with the expected content",)

    def setUp(self):
        super().setUp()
        self.project = None
        self.assert_ok(self.cli("init_swarm.py", "init", project=False), "init_swarm")
        body = self.assert_ok(
            self.cli("discover_project.py", "create", "--name", "Evidence Gate Project",
                     "--goal-statement", "Deliver a delivery whose acceptance evidence is concrete.",
                     project=False),
            "discover_project")
        self.project = helpers.find_first_key(body, "project_id")
        self.assertIsNotNone(self.project, msg="create did not return a project_id")
        self.assert_ok(self.cli("discover_project.py", "join", "--capabilities", ALL_CAPS,
                                "--name", "Evidence agent"), "discover_project")
        self.assert_ok(self.cli("discover_project.py", "join", "--capabilities", ALL_CAPS,
                                "--name", "Independent verifier", agent="A-test-02"),
                       "discover_project")
        task_draft = {
            "title": "Deliver an artifact with evidence",
            "type": "implementation",
            "objective": "Produce artifacts/report.md and cite real evidence for each criterion.",
            "inputs": [],
            "outputs": ["artifacts/report.md"],
            "dependencies": [],
            "acceptance_criteria": list(self.CRITERIA),
            "required_capabilities": ["implementation"],
            "estimated_cost": 2,
            "priority": 50,
            "benefit": 60,
            "risk_level": "low",
        }
        draft_path = self.write_json(self.next_draft_path("task"), task_draft)
        created = self.assert_ok(
            self.cli("validate_task.py", "create", "--file", str(draft_path),
                     "--ready", "--dedup-mode", "strict"),
            "validate_task")
        self.task = helpers.find_first_key(created, "task_id")
        self.artifact = helpers.project_dir(self.home, self.project) / "artifacts" / "report.md"
        helpers.write_text_file(self.artifact, "verified deliverable content\n")
        self.digest, self.size = helpers.sha256_of(self.artifact)
        self.assert_ok(self.cli("claim_task.py", "claim", "--task", self.task, "--lease", "600"),
                       "claim_task")

    # -- helpers -----------------------------------------------------------------------

    def delivery_draft(self, evidence="artifacts/report.md#L1", passed=True):
        return {
            "project_id": self.project,
            "task_id": self.task,
            "agent_id": self.AGENT,
            "summary": "Delivered artifacts/report.md; evidence points at the artifact.",
            "artifacts": [{"path": "artifacts/report.md",
                           "sha256": self.digest, "bytes": self.size}],
            "tests": [{"command": "python -c \"print(1)\"", "exit_code": 0,
                       "result_path": None}],
            "acceptance": [{"criterion": self.CRITERIA[0], "passed": passed,
                            "evidence": evidence}],
            "known_limits": [],
            "follow_ups": [],
        }

    def run_check(self, evidence, passed=True):
        path = self.write_json(self.next_draft_path("delivery"),
                               self.delivery_draft(evidence, passed))
        return self.cli("validate_delivery.py", "check", "--file", str(path))

    def run_submit(self, evidence, passed=True):
        path = self.write_json(self.next_draft_path("delivery"),
                               self.delivery_draft(evidence, passed))
        return self.cli("validate_delivery.py", "submit", "--task", self.task,
                        "--file", str(path))

    def delivery_files(self):
        delivery_dir = helpers.project_dir(self.home, self.project) / "delivery"
        return sorted(delivery_dir.glob("DL-*.json"))

    # -- placeholders and hedging are rejected -----------------------------------------

    def test_submit_rejects_empty_evidence(self):
        before = len(self.delivery_files())
        body = self.assert_failure(self.run_submit(""), code="EVIDENCE_INVALID",
                                   exit_code=helpers.EXIT_USAGE,
                                   note="empty acceptance evidence must not be accepted")
        self.assertIn("no evidence", json.dumps(body, ensure_ascii=False).lower())
        self.assertEqual(len(self.delivery_files()), before,
                         msg="a rejected delivery must not be written")

    def test_check_and_submit_reject_placeholder_variants(self):
        for evidence in ("TBD", "pending", "N/A", "-", "—", "未验证", "待验证",
                         "should work", "not verified", "看起来没问题", "应该可以"):
            check = self.run_check(evidence)
            self.assert_failure(check, code="EVIDENCE_INVALID",
                                exit_code=helpers.EXIT_USAGE,
                                note="placeholder evidence %r must fail check" % evidence)
            submit = self.run_submit(evidence)
            self.assert_failure(submit, code="EVIDENCE_INVALID",
                                exit_code=helpers.EXIT_USAGE,
                                note="placeholder evidence %r must fail submit" % evidence)

    def test_rejected_placeholder_leaves_task_claimable_and_no_delivery(self):
        before = len(self.delivery_files())
        self.assert_failure(self.run_submit("looks right"),
                            code="EVIDENCE_INVALID", exit_code=helpers.EXIT_USAGE)
        self.assertEqual(len(self.delivery_files()), before)
        task = helpers.read_task(self.home, self.project, self.task)
        self.assertIn(task.get("status"), ("claimed", "in_progress"),
                      msg="a rejected submit must not move the task to review")
        self.assertEqual(task.get("status"), "claimed")

    def test_anchorless_proof_is_rejected(self):
        # Real-looking prose without a citable anchor still cannot be verified.
        self.assert_failure(self.run_submit("我已经跑过测试，全部通过"),
                            code="EVIDENCE_INVALID", exit_code=helpers.EXIT_USAGE,
                            note="prose without a path/hash/command anchor must fail")

    # -- concrete evidence is accepted -------------------------------------------------

    def test_concrete_anchors_pass_check(self):
        anchors = (
            "artifacts/report.md#L10",
            "sha256:0123456789abcdef",
            "python -m unittest discover -s tests (exit_code=0)",
            "artifacts/验收.md 复核通过",
            "tests/out.txt: 12 tests passed",
        )
        for evidence in anchors:
            body = self.assert_ok(self.run_check(evidence), "validate_delivery")
            self.assertTrue(body["data"]["valid"],
                            msg="evidence %r should pass check: %r" % (evidence, body))

    def test_valid_delivery_submits_and_verifies(self):
        submit = self.run_submit("artifacts/report.md#L1")
        body = self.assert_ok(submit, "validate_delivery")
        self.assertFalse(body["data"]["delivery"].get("evidence_errors"))
        verify = self.cli("validate_delivery.py", "verify", "--task", self.task,
                          "--by", "A-test-02")
        verified = self.assert_ok(verify, "validate_delivery")
        self.assertEqual(verified["data"]["task_status"], "completed")

    def test_unregistered_verifier_is_rejected(self):
        self.assert_ok(self.run_submit("artifacts/report.md#L1"), "validate_delivery")
        verify = self.cli("validate_delivery.py", "verify", "--task", self.task,
                          "--by", "A-never-registered", agent="A-test-02")
        body = self.assert_failure(verify, code="AGENT_NOT_FOUND",
                                   exit_code=helpers.EXIT_NOT_FOUND,
                                   note="--by must be a registered participant")
        self.assertIn("not a registered agent", json.dumps(body, ensure_ascii=False))
        task = helpers.read_task(self.home, self.project, self.task)
        self.assertEqual(task.get("status"), "review",
                         msg="a rejected verifier identity must not change the task")

    def test_missing_test_result_path_is_rejected(self):
        draft = self.delivery_draft("artifacts/report.md#L1")
        draft["tests"] = [{"command": "echo fabricated-never-run", "exit_code": 0,
                           "result_path": "tests/missing.out"}]
        path = self.write_json(self.next_draft_path("delivery"), draft)
        result = self.cli("validate_delivery.py", "check", "--file", str(path))
        self.assertIn("result_path", result.stdout_bytes.decode("utf-8", "replace"))
        self.assertNotEqual(result.returncode, 0,
                            msg=result.describe("a dangling test result_path is not evidence"))

    # -- tampered evidence is caught at verify time ------------------------------------

    def test_verify_rejects_evidence_tampered_after_submit(self):
        self.assert_ok(self.run_submit("artifacts/report.md#L1"), "validate_delivery")
        files = self.delivery_files()
        self.assertEqual(len(files), 1, msg="expected exactly one submitted delivery")
        doc = json.loads(files[0].read_text(encoding="utf-8"))
        doc["acceptance"][0]["evidence"] = "should work"
        files[0].write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        verify = self.cli("validate_delivery.py", "verify", "--task", self.task,
                          "--by", "A-test-02")
        body = self.assert_failure(verify, code="ACCEPTANCE_UNMET",
                                   exit_codes=(helpers.EXIT_USAGE,))
        self.assertIn("evidence", json.dumps(body, ensure_ascii=False).lower())
        task = helpers.read_task(self.home, self.project, self.task)
        self.assertEqual(task.get("status"), "ready",
                         msg="failed verification returns the task to the ready "
                             "pool with no holder (v1.11 handoff)")
        self.assertIsNone(task.get("claim"))

    # -- 策略 C：冻结证据快照，免疫提交后的并行写入/竞争版本 ----------------------------

    def test_verify_uses_frozen_snapshot_not_competing_live_version(self):
        # 复现多 agent 竞争版本：submit 冻结证据快照后，另一 agent 把活文件写成不同内容，
        # 本交付验收仍对快照校验通过（不做时间戳取证），且竞争版本原样保留（非破坏性）。
        self.assert_ok(self.run_submit("artifacts/report.md#L1"), "validate_delivery")
        delivery = json.loads(self.delivery_files()[0].read_text(encoding="utf-8"))
        art = delivery["artifacts"][0]
        self.assertIn("blob", art, "submit 必须记录不可变证据快照 blob")
        pdir = helpers.project_dir(self.home, self.project)
        blob = pdir / art["blob"]
        self.assertTrue(blob.is_file(), "blob 快照必须落盘")
        original = self.artifact.read_bytes()
        self.assertEqual(blob.read_bytes(), original, "快照内容 == 提交时的交付物")
        # 另一个 agent 并行把活文件写成竞争版本（不同字节）。
        helpers.write_text_file(self.artifact, "COMPETING parallel version\n" * 200)
        self.assertNotEqual(self.artifact.read_bytes(), original)
        # verify 对冻结快照校验 → 仍通过，不被竞争版本干扰。
        verify = self.cli("validate_delivery.py", "verify", "--task", self.task,
                          "--by", "A-test-02")
        verified = self.assert_ok(verify, "validate_delivery")
        self.assertEqual(verified["data"]["task_status"], "completed")
        # 非破坏性：竞争版本原样保留，未被删除/覆盖。
        self.assertTrue(self.artifact.is_file())
        self.assertNotEqual(self.artifact.read_bytes(), original)

    def test_snapshot_is_content_addressed_and_idempotent(self):
        self.assert_ok(self.run_submit("artifacts/report.md#L1"), "validate_delivery")
        pdir = helpers.project_dir(self.home, self.project)
        blob = pdir / "artifacts" / ".blobs" / self.digest
        self.assertTrue(blob.is_file())
        # 再次快照同一内容 → 复用同一 blob（内容寻址、幂等）。
        again = lib.snapshot_artifact_blob(pdir, self.artifact, self.digest)
        self.assertEqual(str(again), str(blob))

    # -- boundary: only the real placeholder word is rejected --------------------------

    def test_word_boundary_placeholder_is_not_overmatched(self):
        # "pendingness" is not the placeholder "pending"; a concrete anchor makes
        # this acceptable (Agensh verifier.py:30-44 boundary behaviour).
        self.assert_ok(self.run_check("pendingness does not apply; artifacts/report.md#L2"),
                       "validate_delivery")


if __name__ == "__main__":  # pragma: no cover
    unittest.main(verbosity=2)
