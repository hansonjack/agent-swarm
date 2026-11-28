"""preflight.py（环境自检 + 控制台插件自动安装）的单元测试。

只用临时目录 + mock，不联网、不改真实 profile。
"""
from __future__ import annotations

import json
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
    def test_ok_requires_dsh_plugin_and_windows(self):
        with mock.patch.object(preflight, "has_dsh", return_value=True), \
             mock.patch.object(preflight, "has_console_plugin", return_value=True), \
             mock.patch.object(preflight, "detect_platform", return_value="windows"):
            self.assertTrue(preflight.check()["ok"])
        with mock.patch.object(preflight, "has_dsh", return_value=True), \
             mock.patch.object(preflight, "has_console_plugin", return_value=False), \
             mock.patch.object(preflight, "detect_platform", return_value="windows"):
            result = preflight.check()
            self.assertFalse(result["ok"])
            self.assertTrue(any("agent-swarm-console" in s for s in result["next_steps"]))
        with mock.patch.object(preflight, "has_dsh", return_value=True), \
             mock.patch.object(preflight, "has_console_plugin", return_value=True), \
             mock.patch.object(preflight, "detect_platform", return_value="darwin"):
            result = preflight.check()
            self.assertFalse(result["ok"])
            self.assertTrue(any("只适配 Windows" in s for s in result["next_steps"]))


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
