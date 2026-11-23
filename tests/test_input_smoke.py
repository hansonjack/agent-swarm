"End-to-end input automation smoke: real launch, fake CLI, shared join."

from __future__ import annotations

import contextlib
import io
import json
import pathlib
import sys
import time
import unittest

try:
    import helpers
except ImportError:
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
    import helpers

REPO = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "scripts"
sys.path.insert(0, str(SCRIPTS))
GOAL_TEXT = "build an input automation smoke project"


class InputSmokeTests(helpers.SwarmTestCase):
    def setUp(self):
        super().setUp()
        self.assert_ok(
            self.cli("init_swarm.py", "init", "--no-input-setup", project=False),
            "init_swarm",
        )
        self.goal = self.home / "goal.txt"
        self.goal.write_text(GOAL_TEXT, encoding="utf-8")

    def configure_fake_cli(self):
        self.assert_ok(
            self.cli(
                "swarm.py", "input", "setup", "--home", self.home, "--yes",
                "--enable", "claude_code", "--json", project=False,
            ),
            "swarm",
        )
        path = self.home / "input" / "clients.json"
        config = json.loads(path.read_text(encoding="utf-8"))
        fake = REPO / "tests" / "fixtures" / "fake_cli_join.py"
        entry = config["clients"]["claude_code"]
        entry["enabled"] = True
        entry["launch"] = {
            "command": sys.executable,
            "arguments": [str(fake), "-p", "{entry}"],
            "stdin": True,
            "mode": "background",
        }
        config.setdefault("input", {})["auto_dispatch"] = False
        for client_id, value in config["clients"].items():
            if client_id != "claude_code":
                value["enabled"] = False
        path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")

    def test_launch_spawns_fake_cli_and_observes_joined(self):
        self.configure_fake_cli()
        record_path = self.home / "fake-cli-record.json"
        body = self.assert_ok(
            self.cli(
                "swarm.py", "launch", "--home", self.home,
                "--client", "dsh", "--agent", "A-dsh-host",
                "--goal-file", str(self.goal),
                "--working-directory", str(REPO),
                "--targets", "claude_code", "--json", project=False,
                env={
                    "FAKE_CLI_RECORD": str(record_path),
                    "AGENT_SWARM_PROJECT": "",
                },
                timeout=180,
            ),
            "swarm",
        )
        data = body["data"]
        self.assertEqual(data["status"], "COMPLETED", msg="launch must complete")
        self.assertEqual(data["states"].get("claude_code"), "JOINED")
        self.assertIn("claude_code", data["joined"])
        done_marker = pathlib.Path(str(record_path) + ".done")
        for _ in range(400):
            if done_marker.is_file():
                break
            time.sleep(0.05)
        self.assertTrue(record_path.is_file(), msg="fake CLI did not write its record")
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record_env = record.get("env") or {}
        prompt = record.get("prompt") or ""
        self.assertEqual(prompt, "/agent-swarm " + GOAL_TEXT)
        self.assertEqual(prompt.count("/agent-swarm"), 1)
        self.assertNotIn(chr(10), prompt)
        self.assertNotIn("Program Files/Git", prompt)
        self.assertEqual(record_env.get("AGENT_SWARM_ENTRY_PROMPT"), prompt)
        self.assertEqual(record_env.get("AGENT_SWARM_CLIENT"), "claude-code")
        agent = record_env.get("AGENT_SWARM_AGENT") or ""
        self.assertTrue(helpers.AGENT_ID_RE.match(agent), msg="invalid agent id %r" % agent)
        from input.cli_base import _agent_id_for
        observed_launch_id = record_env.get("AGENT_SWARM_LAUNCH_ID") or ""
        self.assertEqual(agent, _agent_id_for("claude_code", observed_launch_id))
        self.assertRegex(agent, r"^A-claude-code-cli-[0-9a-f]{12}$")
        goal_env = record_env.get("AGENT_SWARM_GOAL_FILE") or ""
        self.assertTrue(pathlib.Path(goal_env).is_file(), msg="goal env must point to a file")
        for key in ("AGENT_SWARM_HOME", "AGENT_SWARM_LAUNCH_ID", "AGENT_SWARM_WORKDIR"):
            self.assertTrue(record_env.get(key), msg="%s must be exported" % key)
        self.assertIn("AGENT_SWARM_PROJECT", record_env)
        launch_id = data["launch_id"]
        launch_dir = self.home / "input" / "launches" / launch_id
        for name in ("launch.json", "goal.txt", "entry.txt"):
            self.assertTrue((launch_dir / name).is_file(), msg="%s must persist through JOINED" % name)
        status = self.assert_ok(
            self.cli(
                "swarm.py", "input", "status", "--home", self.home,
                "--launch", launch_id, "--json", project=False,
            ),
            "swarm",
        )
        rows = status["data"]["dispatch"]
        self.assertTrue(rows, msg="dispatch rows must exist")
        self.assertEqual(rows[-1]["state"], "JOINED")
        goal_key = data["launch"]["goal_key"]
        project_id = "P-goal-" + goal_key[:12]
        project_dir = self.home / "projects" / project_id
        self.assertTrue(project_dir.is_dir(), msg="project dir %s must exist" % project_id)
        project = json.loads((project_dir / "PROJECT.json").read_text(encoding="utf-8"))
        self.assertEqual(project["goal"]["statement"], GOAL_TEXT)
        joined_events = []
        for event_file in sorted((project_dir / "board" / "events").glob("*.jsonl")):
            for line in event_file.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                event = json.loads(line)
                if event.get("type") == "agent.joined":
                    joined_events.append(event)
        self.assertTrue(
            any(event.get("client") == "claude-code" for event in joined_events),
            msg="agent.joined event for claude-code must exist",
        )
        self.assertTrue(pathlib.Path(str(record_path) + ".done").is_file(), msg="fake CLI must finish")
        self.assertEqual((record.get("enter") or {}).get("exit_code"), 0)


class InputSmokeRunnerTests(helpers.SwarmTestCase):
    """Deterministic runner/CLI coverage: report shape, cleanup, failures."""

    def setUp(self):
        super().setUp()
        from input import smoke
        self.smoke = smoke
        self._homes = []
        self.addCleanup(self._cleanup_homes)

    def _cleanup_homes(self):
        import shutil
        for home in self._homes:
            shutil.rmtree(home, ignore_errors=True)

    def _run(self, **kwargs):
        report = self.smoke.run(**kwargs)
        self._homes.append(report["home"])
        return report

    def test_run_reports_every_stage_and_joined_state(self):
        report = self._run(keep_home=True)
        self.assertTrue(report["ok"], msg="smoke report: %r" % (report,))
        names = [stage["name"] for stage in report["stages"]]
        for required in ("init", "input_setup", "input_validate",
                         "launch_dry_run", "simulated_enter",
                         "dispatch_no_verify", "guard_workdir_mismatch",
                         "guard_unknown_adapter"):
            self.assertIn(required, names)
        failed = [stage for stage in report["stages"] if not stage["ok"]]
        self.assertEqual(failed, [], msg="failing stages: %r" % (failed,))
        dispatch = next(stage for stage in report["stages"]
                        if stage["name"] == "dispatch_no_verify")
        self.assertEqual(dispatch["client"], "claude_code")
        self.assertEqual(dispatch["state"], "JOINED")
        self.assertEqual(report["joined"], ["claude_code"])
        self.assertEqual(report["states"], dict([("claude_code", "JOINED")]))
        self.assertTrue(pathlib.Path(report["home"]).is_dir())

    def test_default_run_deletes_temp_home(self):
        report = self._run()
        self.assertTrue(report["ok"])
        self.assertEqual(report["cleanup"], "deleted")
        self.assertFalse(pathlib.Path(report["home"]).exists())
        # The report must stay serializable even after the home is gone.
        self.assertIs(json.loads(json.dumps(report))["ok"], True)

    def test_keep_home_preserves_path_in_report(self):
        report = self._run(keep_home=True)
        self.assertTrue(report["ok"])
        self.assertEqual(report["cleanup"], "kept")
        self.assertTrue(report["home_preserved"])
        self.assertTrue(pathlib.Path(report["home"]).is_dir())

    def test_cli_report_roundtrips_and_keeps_home(self):
        report_path = self.home / "input-smoke-report.json"
        body = self.assert_ok(
            self.cli("swarm.py", "input", "smoke",
                     "--report", str(report_path), "--json"),
            "swarm")
        self.assertIs(body["data"]["ok"], True)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self._homes.append(report["home"])
        self.assertTrue(report["ok"])
        self.assertEqual(report["cleanup"], "kept")
        self.assertEqual(body["data"].get("report_path"), str(report_path))
        self.assertTrue(pathlib.Path(report["home"]).is_dir())

    def test_failure_injection_yields_not_ok_and_nonzero_exit(self):
        original = self.smoke._run_happy_path

        def injected(stages, *args, **kwargs):
            self.smoke._record(stages, "injected_stage", False,
                               error_code="INPUT_CONFIG_INVALID")
            raise self.smoke._Abort("injected_stage")

        self.smoke._run_happy_path = injected
        try:
            report = self._run()
            self.assertIs(report["ok"], False)
            failed = [stage for stage in report["stages"] if not stage["ok"]]
            self.assertEqual(failed[-1]["name"], "injected_stage")
            self.assertEqual(failed[-1]["error_code"], "INPUT_CONFIG_INVALID")
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = self.smoke.main(["--json"])
            self.assertNotEqual(code, 0)
            cli_report = json.loads(buffer.getvalue())
            self._homes.append(cli_report["home"])
            self.assertIs(cli_report["ok"], False)
        finally:
            self.smoke._run_happy_path = original


if __name__ == "__main__":
    unittest.main()
