"""Input automation layer: setup, launch descriptor, broker, adapters.

Desktop UIA itself is optional (uiautomation/pywinauto may be absent); these
tests cover the stdlib configuration/dispatch/join plumbing and the adapter
contracts, not a live Win32 window.
"""

from __future__ import annotations

import json
import pathlib
import sys
import unittest

try:
    import helpers
except ImportError:
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
    import helpers

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))


class InputTests(helpers.SwarmTestCase):
    def setUp(self):
        super().setUp()
        self.assert_ok(self.cli("init_swarm.py", "init", "--no-input-setup",
                                project=False), "init_swarm")
        self.goal = self.home / "goal.txt"
        self.goal.write_text("build an input automation smoke project",
                             encoding="utf-8")

    def input_cli(self, *args, **kwargs):
        return self.cli("swarm.py", "input", *args, **kwargs)

    def setup(self, *args):
        body = self.assert_ok(self.input_cli(
            "setup", "--home", self.home, "--yes", "--json", *args, project=False),
            "swarm")
        return body

    def test_setup_writes_eleven_clients_and_is_editable(self):
        body = self.setup("--enable", "dsh,zcode,codex")
        self.assertEqual(set(body["data"]["enabled"]), {"dsh", "zcode", "codex"})
        path = self.home / "input" / "clients.json"
        cfg = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(len(cfg["clients"]), 11)
        self.assertTrue(cfg["clients"]["dsh"]["enabled"])
        # manual delete/disable is respected by the next read
        cfg["clients"]["zcode"]["enabled"] = False
        cfg["clients"].pop("codex")
        path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
        listed = self.assert_ok(self.input_cli(
            "list", "--home", self.home, "--json", project=False), "swarm")
        rows = {row["client_id"]: row for row in listed["data"]["clients"]}
        self.assertFalse(rows["zcode"]["enabled"])
        self.assertNotIn("codex", rows)

    def test_launch_excludes_initiator_and_dry_runs(self):
        self.setup("--enable", "dsh,zcode,claude_code")
        body = self.assert_ok(self.cli(
            "swarm.py", "launch", "--home", self.home, "--client", "dsh",
            "--agent", "A-dsh-host", "--goal-file", str(self.goal),
            "--targets", "dsh,zcode,claude_code", "--dry-run", "--json",
            project=False), "swarm")
        launch_id = body["data"]["launch_id"]
        self.assertNotIn("dsh", body["data"]["states"])
        self.assertEqual(body["data"]["states"]["zcode"], "DRY_RUN")
        launch = json.loads((self.home / "input" / "launches" / launch_id /
                             "launch.json").read_text(encoding="utf-8"))
        self.assertEqual(launch["initiator"]["client"], "dsh")
        # v1.13.5: the injected prompt forwards the user's original goal text,
        # not a synthetic join token.
        self.assertTrue(launch["entry_prompt"].startswith("/agent-swarm "))
        self.assertIn(self.goal.read_text(encoding="utf-8").split()[0],
                      launch["entry_prompt"])
        self.assertNotIn("--join", launch["entry_prompt"])
        self.assertTrue(launch["goal_sha256"].startswith("sha256:"))

    def test_project_join_event_counts_as_joined_without_ack(self):
        self.setup("--enable", "dsh,claude_code")
        body = self.assert_ok(self.cli(
            "swarm.py", "launch", "--home", self.home, "--client", "dsh",
            "--agent", "A-dsh-host", "--goal-file", str(self.goal),
            "--targets", "claude_code", "--dry-run", "--json",
            project=False), "swarm")
        launch_id = body["data"]["launch_id"]
        # Simulate a goal-forwarding client: the normal enter flow, no ack.
        self.assert_ok(self.cli(
            "discover_project.py", "enter", "--home", self.home,
            "--goal-file", str(self.goal), "--agent", "A-claude-host",
            "--client", "claude_code", "--json", project=False),
            "discover_project")
        dispatched = self.assert_ok(self.input_cli(
            "dispatch", "--home", self.home, "--launch", launch_id,
            "--no-verify", "--json", project=False), "swarm")
        self.assertEqual(dispatched["data"]["states"]["claude_code"], "JOINED")

    def test_join_writes_raw_client_ack_and_dispatch_sees_it(self):
        self.setup("--enable", "dsh,claude_code")
        body = self.assert_ok(self.cli(
            "swarm.py", "launch", "--home", self.home, "--client", "dsh",
            "--agent", "A-dsh-host", "--goal-file", str(self.goal),
            "--targets", "claude_code", "--dry-run", "--json",
            project=False), "swarm")
        launch_id = body["data"]["launch_id"]
        joined = self.assert_ok(self.input_cli(
            "join", "--home", self.home, "--launch", launch_id,
            "--agent", "A-claude-host", "--client", "claude_code", "--json",
            project=False), "swarm")
        self.assertEqual(joined["data"]["ack"]["client_id"], "claude_code")
        dispatched = self.assert_ok(self.input_cli(
            "dispatch", "--home", self.home, "--launch", launch_id,
            "--no-verify", "--json", project=False), "swarm")
        self.assertEqual(dispatched["data"]["states"]["claude_code"], "JOINED")

    def test_join_requires_matching_working_directory(self):
        self.setup("--enable", "dsh,claude_code")
        project = self.home / "project"
        project.mkdir()
        goal = project / "goal.txt"
        goal.write_text("working directory test", encoding="utf-8")
        body = self.assert_ok(self.cli(
            "swarm.py", "launch", "--home", self.home, "--client", "dsh",
            "--agent", "A-dsh-host", "--goal-file", str(goal),
            "--working-directory", str(project),
            "--targets", "claude_code", "--dry-run", "--json",
            project=False), "swarm")
        launch_id = body["data"]["launch_id"]
        launch = json.loads((self.home / "input" / "launches" / launch_id /
                             "launch.json").read_text(encoding="utf-8"))
        self.assertEqual(pathlib.Path(launch["working_directory"]).resolve(),
                         project.resolve())
        wrong = self.input_cli(
            "join", "--home", self.home, "--launch", launch_id,
            "--agent", "A-claude-host", "--client", "claude_code",
            "--working-directory", str(self.home), "--json", project=False)
        self.assert_failure(wrong, code="INPUT_WORKDIR_MISMATCH", exit_code=3)
        joined = self.assert_ok(self.input_cli(
            "join", "--home", self.home, "--launch", launch_id,
            "--agent", "A-claude-host", "--client", "claude_code",
            "--working-directory", str(project), "--json", project=False),
            "swarm")
        self.assertEqual(pathlib.Path(joined["data"]["working_directory"]).resolve(),
                         project.resolve())
        dispatched = self.assert_ok(self.input_cli(
            "dispatch", "--home", self.home, "--launch", launch_id,
            "--no-verify", "--json", project=False), "swarm")
        self.assertEqual(dispatched["data"]["states"]["claude_code"], "JOINED")

    def test_validate_rejects_unknown_adapter(self):
        self.setup("--enable", "dsh")
        path = self.home / "input" / "clients.json"
        cfg = json.loads(path.read_text(encoding="utf-8"))
        cfg["clients"]["dsh"]["adapter"] = "not_a_client"
        path.write_text(json.dumps(cfg), encoding="utf-8")
        result = self.input_cli("validate", "--home", self.home, "--json",
                                project=False)
        body = self.assert_failure(result, code="INPUT_CONFIG_INVALID",
                                   exit_code=2)
        self.assertTrue(body["error"]["details"]["errors"])

    def test_adapters_expose_capability_and_unknown_client_errors(self):
        body = self.setup("--enable", "dsh,claude_code")
        probe = self.assert_ok(self.input_cli(
            "probe", "--home", self.home, "--client", "claude_code", "--json",
            project=False), "swarm")
        self.assertEqual(probe["data"]["client_id"], "claude_code")
        self.assertIn("capability", probe["data"])
        bad = self.input_cli("probe", "--home", self.home, "--client",
                             "no_such_client", "--json", project=False)
        self.assert_failure(bad, code="INPUT_CLIENT_NOT_FOUND", exit_code=4)

    def test_cdp_target_discovery_is_testable_without_live_chromium(self):
        from input import cdp
        original = cdp._http_json
        try:
            cdp._http_json = lambda port, path, timeout=3.0: [
                {"id": "1", "type": "page", "title": "WorkBuddy",
                 "url": "app://workbuddy", "webSocketDebuggerUrl": "ws://x/1"},
                {"id": "2", "type": "page", "title": "Other",
                 "url": "app://other", "webSocketDebuggerUrl": "ws://x/2"},
            ]
            target = cdp.find_target(9333, "WorkBuddy")
            self.assertEqual(target["id"], "1")
            self.assertIsNone(cdp.find_target(9333, "does-not-exist"))
        finally:
            cdp._http_json = original

    def test_cli_dispatch_exports_client_and_agent_identity(self):
        import time
        from input.adapters.claude_code import Adapter
        from input.contract import ClientSpec, LaunchContext

        out = self.home / "identity.json"
        probe = (
            "import json, os, sys; "
            "json.dump(dict(client=os.environ.get('AGENT_SWARM_CLIENT'), "
            "agent=os.environ.get('AGENT_SWARM_AGENT')), "
            "open(sys.argv[1], 'w', encoding='utf-8'))"
        )
        spec = ClientSpec.from_dict("claude_code", {
            "adapter": "claude_code",
            "kind": "cli",
            "launch": {
                "command": sys.executable,
                "arguments": ["-c", probe, str(out)],
                "stdin": False,
            },
        })
        ctx = LaunchContext(
            home=self.home,
            launch_id="L-20261121-000000-abcdef",
            launch={},
            goal_file=self.goal,
            entry_prompt="/agent-swarm identity probe",
            working_directory=self.home,
        )
        result = Adapter(spec).dispatch(ctx)
        self.assertEqual(result.state, "SENT", msg="dispatch must start the child")
        for _ in range(200):
            if out.is_file():
                break
            time.sleep(0.05)
        self.assertTrue(out.is_file(), msg="child did not write identity.json")
        identity = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(identity.get("client"), "claude-code",
                         msg="AGENT_SWARM_CLIENT must be the canonical client id")
        agent = identity.get("agent") or ""
        self.assertTrue(helpers.AGENT_ID_RE.match(agent),
                        msg="AGENT_SWARM_AGENT must be a valid agent id, got %r" % agent)
        from input.cli_base import _agent_id_for
        expected = _agent_id_for("claude_code", "L-20261121-000000-abcdef")
        self.assertRegex(expected, r"^A-claude-code-cli-[0-9a-f]{12}$")
        self.assertEqual(agent, expected)
        self.assertNotEqual(
            _agent_id_for("claude_code", "L-20261121-000000-abcdef"),
            _agent_id_for("claude_code", "L-20261121-000001-abcdef"),
            msg="two launches must not share an agent id")


if __name__ == "__main__":
    unittest.main()
