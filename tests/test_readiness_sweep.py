"""v1.16 readiness sweep: proposed tasks whose dependencies finished must become
claimable, otherwise the board looks empty and every agent but the frontier
holder idles (observed live: 11 agents online, current_tasks=[], 1 in_progress,
7 proposed). Also covers the bottleneck report that explains why the graph can
only ever expose one claimable task.
"""
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

REPO = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "scripts"
sys.path.insert(0, str(SCRIPTS))

import swarmlib as lib  # noqa: E402


def _run(script, args, home):
    env = {"PYTHONIOENCODING": "utf-8", "PATH": "/usr/bin:/bin"}
    import os
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    out = subprocess.run(
        [sys.executable, str(SCRIPTS / script)] + args + ["--home", str(home), "--json"],
        capture_output=True, text=True, encoding="utf-8", env=env)
    try:
        payload = json.loads(out.stdout or "{}")
    except json.JSONDecodeError:  # pragma: no cover - diagnostic aid
        payload = {"stdout": out.stdout, "stderr": out.stderr}
    return out.returncode, payload


def _write_task(pdir, task_id, status, deps=None, risk="low"):
    doc = {
        "task_id": task_id, "project_id": pdir.name, "title": task_id,
        "type": "implementation", "objective": "obj", "inputs": [],
        "outputs": ["out"], "dependencies": deps or [],
        "acceptance_criteria": ["a"], "required_capabilities": ["implementation"],
        "estimated_cost": 1, "priority": "normal", "risk_level": risk,
        "benefit": 1, "created_by": "A-test-host", "created_at": lib.ts_str(),
        "updated_at": lib.ts_str(), "version": 1, "claim": None,
        "result": None, "status": status,
    }
    lib.write_json(lib.task_path(pdir, task_id), doc)
    return doc


class ReadinessSweepTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = pathlib.Path(self.tmp.name)
        code, payload = _run("swarm.py", ["init"], self.home)
        self.assertEqual(code, 0, payload)
        code, payload = _run("discover_project.py", [
            "enter", "--goal-text", "readiness sweep fixture", "--agent",
            "A-test-host", "--client", "other", "--role", "coordinator"],
            self.home)
        self.assertEqual(code, 0, payload)
        self.pid = payload["data"]["project_id"]
        self.pdir = lib.project_dir(self.home, self.pid)
        self.project = lib.read_json(self.pdir / "PROJECT.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_promotes_task_whose_dependency_completed(self):
        _write_task(self.pdir, "T-001", "completed")
        _write_task(self.pdir, "T-002", "proposed", deps=["T-001"])
        report = lib.promote_ready_tasks(self.pdir, self.project, "A-test-host",
                                         "other", None, None)
        self.assertEqual(report["promoted"], ["T-002"])
        self.assertEqual(lib.read_task(self.pdir, "T-002")["status"], "ready")

    def test_leaves_task_with_unfinished_dependency_alone(self):
        _write_task(self.pdir, "T-001", "in_progress")
        _write_task(self.pdir, "T-002", "proposed", deps=["T-001"])
        report = lib.promote_ready_tasks(self.pdir, self.project, "A-test-host",
                                         "other", None, None)
        self.assertEqual(report["promoted"], [])
        self.assertEqual(lib.read_task(self.pdir, "T-002")["status"], "proposed")
        reasons = {row["task_id"]: row["reason"] for row in report["skipped"]}
        self.assertEqual(reasons.get("T-002"), "deps_unsatisfied")

    def test_never_auto_promotes_high_risk(self):
        _write_task(self.pdir, "T-001", "completed")
        _write_task(self.pdir, "T-002", "proposed", deps=["T-001"], risk="high")
        report = lib.promote_ready_tasks(self.pdir, self.project, "A-test-host",
                                         "other", None, None)
        self.assertEqual(report["promoted"], [])
        self.assertEqual(lib.read_task(self.pdir, "T-002")["status"], "proposed")
        reasons = {row["task_id"]: row["reason"] for row in report["skipped"]}
        self.assertEqual(reasons.get("T-002"), "high_risk_needs_approval")

    def test_dry_run_changes_nothing(self):
        _write_task(self.pdir, "T-001", "completed")
        _write_task(self.pdir, "T-002", "proposed", deps=["T-001"])
        report = lib.promote_ready_tasks(self.pdir, self.project, "A-test-host",
                                         "other", None, None, dry_run=True)
        self.assertEqual(report["promoted"], ["T-002"])
        self.assertEqual(lib.read_task(self.pdir, "T-002")["status"], "proposed")

    def test_reports_the_bottleneck_that_serializes_the_board(self):
        _write_task(self.pdir, "T-001", "in_progress")
        for index in range(2, 5):
            _write_task(self.pdir, "T-%03d" % index, "proposed", deps=["T-001"])
        report = lib.promote_ready_tasks(self.pdir, self.project, "A-test-host",
                                         "other", None, None)
        self.assertEqual(report["promoted"], [])
        self.assertTrue(report["bottlenecks"], report)
        top = report["bottlenecks"][0]
        self.assertEqual(top["task_id"], "T-001")
        self.assertEqual(top["blocks"], 3)

    def test_cli_reports_promoted_count(self):
        _write_task(self.pdir, "T-001", "completed")
        _write_task(self.pdir, "T-002", "proposed", deps=["T-001"])
        code, payload = _run("swarm.py", [
            "refresh-readiness", "--project", self.pid], self.home)
        self.assertEqual(code, 0, payload)
        self.assertEqual(payload["data"]["promoted_total"], 1)
        self.assertEqual(lib.read_task(self.pdir, "T-002")["status"], "ready")


if __name__ == "__main__":
    unittest.main()