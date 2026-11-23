"""策略 C：每客户端容量覆盖 defaults.client_capacity.<client>（CLI 弹性扩到 hard_cap）。"""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import swarmlib as lib


def _write_agent(pdir, agent_id, client, last_seen):
    d = pathlib.Path(pdir) / "agents"
    d.mkdir(parents=True, exist_ok=True)
    (d / (agent_id + ".json")).write_text(json.dumps({
        "agent_id": agent_id, "client": client, "status": "active",
        "last_seen": last_seen, "metadata": {"role": "worker"},
    }), encoding="utf-8")


class ClientCapacityOverrideTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="swarm-cap-")
        self.pdir = pathlib.Path(self.tmp) / "projects" / "P-test"
        (self.pdir / "agents").mkdir(parents=True, exist_ok=True)
        self.now = lib.now_utc()
        self.iso = self.now.strftime("%Y-%m-%dT%H:%M:%SZ")

    def test_global_default_without_override(self):
        cfg = {"defaults": {"max_agents_per_client": 4}}
        self.assertEqual(lib.max_agents_per_client(cfg), 4)
        self.assertEqual(lib.max_agents_per_client(cfg, "claude_code"), 4)

    def test_per_client_override(self):
        cfg = {"defaults": {"max_agents_per_client": 4,
                            "client_capacity": {"claude-code": 8}}}
        self.assertEqual(lib.max_agents_per_client(cfg, "claude_code"), 8)
        self.assertEqual(lib.max_agents_per_client(cfg, "claude-code"), 8)
        # 未覆盖的客户端回退全局
        self.assertEqual(lib.max_agents_per_client(cfg, "pi"), 4)

    def test_client_agent_stats_uses_override(self):
        cfg = {"defaults": {"max_agents_per_client": 4,
                            "client_capacity": {"claude-code": 8},
                            "agent_stale_seconds": 900}}
        for i in range(1, 6):  # 5 个活跃 claude worker（超过全局 4，但 ≤ 覆盖 8）
            _write_agent(self.pdir, "A-claude-code-auto-w%d" % i, "claude-code", self.iso)
        stats = lib.client_agent_stats(self.pdir, "claude_code", cfg)
        self.assertEqual(stats["capacity"], 8)
        self.assertEqual(stats["active"], 5)
        self.assertEqual(stats["slots_free"], 3)

    def test_check_capacity_allows_up_to_override(self):
        cfg = {"defaults": {"max_agents_per_client": 4,
                            "client_capacity": {"claude-code": 8},
                            "agent_stale_seconds": 900}}
        for i in range(1, 8):  # 7 个活跃
            _write_agent(self.pdir, "A-claude-code-auto-w%d" % i, "claude-code", self.iso)
        # 第 8 个仍允许（active 7 < capacity 8）
        stats = lib.check_client_capacity(self.pdir, "claude_code", cfg)
        self.assertEqual(stats["active"], 7)
        # 第 9 个超限（active 8 >= capacity 8）
        _write_agent(self.pdir, "A-claude-code-auto-w8", "claude-code", self.iso)
        with self.assertRaises(lib.SwarmError) as ctx:
            lib.check_client_capacity(self.pdir, "claude_code", cfg)
        self.assertEqual(ctx.exception.code, "CLIENT_CAPACITY_EXCEEDED")

    def test_stale_agents_free_slots(self):
        import datetime
        cfg = {"defaults": {"max_agents_per_client": 4, "agent_stale_seconds": 900}}
        old = (self.now - datetime.timedelta(seconds=2000)).strftime("%Y-%m-%dT%H:%M:%SZ")
        _write_agent(self.pdir, "A-pi-auto-w1", "pi", old)       # stale
        _write_agent(self.pdir, "A-pi-auto-w2", "pi", self.iso)  # active
        stats = lib.client_agent_stats(self.pdir, "pi", cfg)
        self.assertEqual(stats["active"], 1)
        self.assertEqual(stats["slots_free"], 3)


class ParallelDefaultsTests(unittest.TestCase):
    def test_coordinator_worker_max_concurrency_defaults(self):
        d = lib.DEFAULT_CONFIG["defaults"]
        self.assertEqual(d["coordinator_max_concurrency"], 3)
        self.assertEqual(d["worker_max_concurrency"], 1)

    def test_config_schema_accepts_parallel_keys(self):
        import json
        schema = json.loads((pathlib.Path(__file__).resolve().parent.parent
                             / "schemas" / "config.schema.json").read_text(encoding="utf-8"))
        props = schema["properties"]["defaults"]["properties"]
        self.assertIn("client_capacity", props)
        self.assertIn("coordinator_max_concurrency", props)
        self.assertIn("worker_max_concurrency", props)


if __name__ == "__main__":
    unittest.main()
