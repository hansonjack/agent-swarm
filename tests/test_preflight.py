"""preflight.py（环境自检 + 控制台插件自动安装）的单元测试。

只用临时目录 + mock，不联网、不改真实 profile。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import preflight  # noqa: E402


def _make_profile(root: Path, bundles=None):
    prof = root / "profiles" / "desktop"
    prof.mkdir(parents=True, exist_ok=True)
    (prof / "package.json").write_text(
        json.dumps({"name": "dsh-profile-desktop", "private": True,
                    "dsh": {"profile": {"bundles": list(bundles or [])}}}),
        encoding="utf-8")
    return prof


class DetectPlatformTests(unittest.TestCase):
    def test_windows(self):
        with mock.patch.object(preflight.platform, "system", return_value="Windows"):
            self.assertEqual(preflight.detect_platform(), "windows")

    def test_darwin_and_linux(self):
        with mock.patch.object(preflight.platform, "system", return_value="Darwin"):
            self.assertEqual(preflight.detect_platform(), "darwin")
        with mock.patch.object(preflight.platform, "system", return_value="Linux"):
            self.assertEqual(preflight.detect_platform(), "linux")


class BundleMergeTests(unittest.TestCase):
    def test_adds_bundle_and_is_idempotent_with_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            prof = _make_profile(Path(tmp))
            changed, info = preflight.merge_bundle_into_profile(prof)
            self.assertTrue(changed, info)
            data = json.loads((prof / "package.json").read_text(encoding="utf-8"))
            self.assertIn("agent-swarm-console", data["dsh"]["profile"]["bundles"])
            self.assertTrue(list(prof.glob("package.json.bak-preflight-*")))
            # 幂等
            changed2, info2 = preflight.merge_bundle_into_profile(prof)
            self.assertFalse(changed2)
            self.assertIn("已含", info2)

    def test_bom_package_json_is_tolerated(self):
        with tempfile.TemporaryDirectory() as tmp:
            prof = _make_profile(Path(tmp))
            pkg = prof / "package.json"
            raw = json.dumps({"name": "x", "dsh": {"profile": {"bundles": []}}})
            pkg.write_text("\ufeff" + raw, encoding="utf-8")
            changed, info = preflight.merge_bundle_into_profile(prof)
            self.assertTrue(changed, info)
            data = json.loads(pkg.read_text(encoding="utf-8-sig"))
            self.assertIn("agent-swarm-console", data["dsh"]["profile"]["bundles"])


class FindProfileTests(unittest.TestCase):
    def test_env_override_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            prof = _make_profile(Path(tmp))
            with mock.patch.dict("os.environ", {"DSH_PROFILE_DIR": str(prof)}, clear=False):
                self.assertEqual(preflight.find_profile_dir(), prof)


class CheckLogicTests(unittest.TestCase):
    def _ctx(self, dsh=True, plugin=True, ov_cli=True, ov_server=True, ov_plugin=True, osname="windows"):
        stack = [
            mock.patch.object(preflight, "has_dsh", return_value=dsh),
            mock.patch.object(preflight, "has_console_plugin", return_value=plugin),
            mock.patch.object(preflight, "has_openviking_cli", return_value=ov_cli),
            mock.patch.object(preflight, "openviking_server_up", return_value=ov_server),
            mock.patch.object(preflight, "has_openviking_plugin", return_value=ov_plugin),
            mock.patch.object(preflight, "detect_platform", return_value=osname),
        ]
        for p in stack:
            p.start()
        return [p.stop for p in stack]

    def test_ok_requires_all(self):
        stops = self._ctx()
        try:
            self.assertTrue(preflight.check()["ok"])
        finally:
            for stop in stops:
                stop()

    def test_missing_console_plugin_is_reported(self):
        stops = self._ctx(plugin=False)
        try:
            result = preflight.check()
            self.assertFalse(result["ok"])
            self.assertTrue(any("agent-swarm-console" in s for s in result["next_steps"]))
        finally:
            for stop in stops:
                stop()

    def test_missing_openviking_is_reported(self):
        stops = self._ctx(ov_server=False)
        try:
            result = preflight.check()
            self.assertFalse(result["ok"])
            self.assertTrue(any("OpenViking" in s for s in result["next_steps"]))
        finally:
            for stop in stops:
                stop()

    def test_non_windows_reports_adjust(self):
        stops = self._ctx(osname="darwin")
        try:
            result = preflight.check()
            self.assertFalse(result["ok"])
            self.assertTrue(any("只适配 Windows" in s for s in result["next_steps"]))
        finally:
            for stop in stops:
                stop()


class OpenVikingTests(unittest.TestCase):
    def test_has_openviking_cli(self):
        with mock.patch.object(preflight.shutil, "which", return_value="/x/ov"):
            self.assertTrue(preflight.has_openviking_cli())
        with mock.patch.object(preflight.shutil, "which", return_value=None):
            self.assertFalse(preflight.has_openviking_cli())

    def test_openviking_server_up(self):
        class FakeSock:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with mock.patch.object(preflight.socket, "create_connection", return_value=FakeSock()):
            self.assertTrue(preflight.openviking_server_up())
        with mock.patch.object(preflight.socket, "create_connection", side_effect=OSError("refused")):
            self.assertFalse(preflight.openviking_server_up())

    def test_has_openviking_plugin(self):
        with tempfile.TemporaryDirectory() as tmp:
            prof = _make_profile(Path(tmp))
            with mock.patch.object(preflight, "_profile_roots", return_value=[prof]):
                self.assertFalse(preflight.has_openviking_plugin())
                (prof / "node_modules" / "@openviking" / "dsh-memory-plugin").mkdir(parents=True)
                self.assertTrue(preflight.has_openviking_plugin())

    def test_shared_ov_conf_default_and_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            with mock.patch.object(preflight.pathlib.Path, "home", return_value=home):
                self.assertEqual(preflight.shared_ov_conf()["url"], "http://127.0.0.1:1933")
                (home / ".openviking").mkdir()
                (home / ".openviking" / "ovcli.conf").write_text(
                    '{"url":"http://10.0.0.5:1933","api_key":"k"}', encoding="utf-8")
                conf = preflight.shared_ov_conf()
                self.assertEqual(conf["url"], "http://10.0.0.5:1933")
                self.assertEqual(conf["api_key"], "k")

    def test_configure_clients_writes_mcp(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            with mock.patch.object(preflight.pathlib.Path, "home", return_value=home), \
                 mock.patch.object(preflight.shutil, "which", return_value=None):
                results = preflight.configure_clients()
            actions = {r["client"]: r["action"] for r in results}
            for cid in ("pi", "workbuddy", "zcode", "claude_code", "codex", "qoder", "opencode"):
                self.assertIn(cid, actions)
            claude = json.loads((home / ".claude.json").read_text(encoding="utf-8"))
            self.assertIn("openviking", claude["mcpServers"])
            self.assertTrue(claude["mcpServers"]["openviking"]["url"].endswith("/mcp"))
            toml = (home / ".codex" / "config.toml").read_text(encoding="utf-8")
            self.assertIn("[mcp_servers.openviking]", toml)

    def test_install_openviking_reports_missing_server(self):
        with mock.patch.object(preflight, "has_openviking_cli", return_value=True), \
             mock.patch.object(preflight, "openviking_server_up", return_value=False), \
             mock.patch.object(preflight, "has_openviking_plugin", return_value=True), \
             mock.patch.dict("os.environ", {}, clear=False):
            os.environ.pop("OPENVIKING_START_CMD", None)
            results = preflight.install_openviking(None)
            server = [r for r in results if r["component"] == "server"][0]
            self.assertFalse(server["ok"])
            self.assertIn("docs.openviking.ai", server["message"])


class InstallFromGithubTests(unittest.TestCase):
    def test_install_copies_plugin_and_registers_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prof = _make_profile(root)

            def fake_clone(_url, dest):
                src = Path(dest) / "console-plugin"
                src.mkdir(parents=True)
                (src / "package.json").write_text(json.dumps({"name": "agent-swarm-console"}), encoding="utf-8")
                (src / "index.js").write_text("export default {}\n", encoding="utf-8")
                return True, ""

            with mock.patch.object(preflight, "_git_clone", side_effect=fake_clone):
                ok, msg = preflight.install_from_github(prof)
            self.assertTrue(ok, msg)
            target = prof / "node_modules" / "agent-swarm-console"
            self.assertTrue((target / "package.json").is_file())
            data = json.loads((prof / "package.json").read_text(encoding="utf-8"))
            self.assertIn("agent-swarm-console", data["dsh"]["profile"]["bundles"])

    def test_install_reports_failure_when_clone_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            prof = _make_profile(Path(tmp))
            with mock.patch.object(preflight, "_git_clone", return_value=(False, "no network")):
                ok, msg = preflight.install_from_github(prof)
            self.assertFalse(ok)
            self.assertIn("no network", msg)
            self.assertFalse((prof / "node_modules" / "agent-swarm-console").exists())


if __name__ == "__main__":
    unittest.main()
