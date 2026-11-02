import json
import pathlib
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import swarm_monitor as mon_mod  # noqa: E402


def iso(sec_offset=0):
    import datetime as dt
    t = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=sec_offset)
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


class MonitorFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = pathlib.Path(self.tmp.name) / "swarm"
        self.project = self.home / "projects" / "P-test"
        (self.project / "board" / "tasks").mkdir(parents=True)
        (self.project / "board" / "events").mkdir(parents=True)
        (self.project / "board" / "claims" / "history").mkdir(parents=True)
        (self.project / "agents").mkdir(parents=True)
        (self.project / "delivery").mkdir(parents=True)
        (self.project / "PROJECT.json").write_text(json.dumps({
            "project_id": "P-test", "name": "test swarm", "status": "active",
            "phase": "implementation", "created_at": iso(-3600), "created_by": "A-dsh-lead",
            "updated_at": iso(-60), "version": 1, "goal_key": "test-goal",
            "goal": {"statement": "test"}, "policy": {},
        }), encoding="utf-8")
        self.write_agent("A-dsh-lead", "dsh", "coordinator", None, iso(-3000), iso(-20))
        self.write_agent("A-zcode-w1", "zcode", "worker", "A-dsh-lead", iso(-2000), iso(-30))
        self.write_task("T-001", "ready", "A-dsh-lead", iso(-1800))
        self.write_claim("T-001", 1, "A-zcode-w1", "zcode", "completed")
        self.write_delivery("DL-001", "T-001", "A-zcode-w1", "ZL", "verified", "A-dsh-lead")
        events = [
            {"event_id": "E-1", "type": "task.created", "ts": iso(-1800),
             "agent_id": "A-dsh-lead", "client": "dsh", "project_id": "P-test",
             "task_id": "T-001", "summary": "created T-001", "details": {}},
            {"event_id": "E-2", "type": "task.claimed", "ts": iso(-1700),
             "agent_id": "A-zcode-w1", "client": "zcode", "project_id": "P-test",
             "task_id": "T-001", "summary": "claimed T-001", "details": {}},
            {"event_id": "E-3", "type": "task.completed", "ts": iso(-600),
             "agent_id": "A-zcode-w1", "client": "zcode", "project_id": "P-test",
             "task_id": "T-001", "summary": "completed T-001", "details": {}},
            {"event_id": "E-4", "type": "delivery.verified", "ts": iso(-500),
             "agent_id": "A-dsh-lead", "client": "dsh", "project_id": "P-test",
             "task_id": "T-001", "summary": "verified DL-001",
             "details": {"verified_by": "A-dsh-lead"}},
        ]
        (self.project / "board" / "events" / "2026-11-02.jsonl").write_text(
            "\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
        self.mon = mon_mod.Monitor(self.home, self.home / "monitor" / "swarm.db")
        self.mon.init()

    def tearDown(self):
        self.tmp.cleanup()

    def write_agent(self, aid, client, role, parent, joined, seen):
        (self.project / "agents" / (aid + ".json")).write_text(json.dumps({
            "agent_id": aid, "client": client, "status": "active",
            "capabilities": ["x"], "max_concurrency": 1, "current_tasks": [],
            "joined_at": joined, "last_seen": seen, "version": 1,
            "metadata": {"role": role, "parent_agent": parent, "client_slot": None},
        }), encoding="utf-8")

    def write_task(self, tid, status, created_by, created_at):
        (self.project / "board" / "tasks" / (tid + ".json")).write_text(json.dumps({
            "task_id": tid, "project_id": "P-test", "title": "task " + tid,
            "type": "implementation", "status": status, "objective": "x",
            "inputs": [], "outputs": [], "dependencies": [], "acceptance_criteria": [],
            "required_capabilities": [], "estimated_cost": 1, "priority": 50,
            "risk_level": "low", "claim": None, "result": None,
            "created_by": created_by, "created_at": created_at,
            "updated_at": iso(-60), "version": 1,
        }), encoding="utf-8")

    def write_claim(self, tid, seq, aid, client, status):
        (self.project / "board" / "claims" / "history" / ("%s.%s.json" % (tid, seq))).write_text(
            json.dumps({"task_id": tid, "project_id": "P-test", "claim_seq": seq,
                        "agent_id": aid, "client": client, "session_id": "s1",
                        "claimed_at": iso(-1700), "lease_until": iso(-1600),
                        "renewed_at": iso(-1690), "fencing_token": "%s-x" % seq,
                        "status": status, "takeover_of": None, "release_reason": "",
                        "version": 1}), encoding="utf-8")

    def write_delivery(self, did, tid, aid, checks, status, verified_by):
        (self.project / "delivery" / (did + ".json")).write_text(json.dumps({
            "delivery_id": did, "project_id": "P-test", "task_id": tid,
            "agent_id": aid, "status": status, "summary": "done",
            "artifacts": [], "tests": [], "acceptance": [], "known_limits": [],
            "follow_ups": [], "checks": {"artifacts_exist": True},
            "submitted_at": iso(-700), "verified_at": iso(-500),
            "verified_by": verified_by, "version": 1,
        }), encoding="utf-8")

    def test_sync_and_attribution(self):
        counts = self.mon.sync(quiet=True)["counts"]
        self.assertEqual(counts["projects"], 1)
        self.assertGreaterEqual(counts["events"], 4)
        tasks = self.mon.tasks()
        self.assertEqual(len(tasks), 1)
        t = tasks[0]
        self.assertEqual(t["created_by_text"], "dsh / A-dsh-lead")
        self.assertEqual(t["claimed_by_text"], "zcode / A-zcode-w1")
        self.assertEqual(t["verified_by_text"], "A-dsh-lead")
        self.assertTrue(t["independent_verify"])
        clients = {c["client"] for c in self.mon.clients()}
        self.assertIn("dsh", clients)
        self.assertIn("zcode", clients)

    def test_idempotent_and_rebuild(self):
        first = self.mon.sync(quiet=True)["counts"]
        second = self.mon.sync(quiet=True)["counts"]
        self.assertEqual(first, second)
        rebuilt = self.mon.sync(rebuild=True, quiet=True)["counts"]
        self.assertEqual(first, rebuilt)
        self.assertTrue(self.mon.verify()["ok"])

    def test_partial_event_line(self):
        path = self.project / "board" / "events" / "2026-11-02.jsonl"
        path.write_text(path.read_text(encoding="utf-8") + '{"event_id":"E-5","type":"task.progress","ts":"%s","agent_id":"A-zcode-w1","project_id":"P-test","task_id":"T-001","summary":"partial"' % iso(-100),
                        encoding="utf-8")
        self.mon.sync(quiet=True)
        before = len(self.mon.timeline())
        with path.open("a", encoding="utf-8") as fh:
            fh.write('}\n')
        self.mon.sync(quiet=True)
        after = len(self.mon.timeline())
        self.assertEqual(after, before + 1)

    def test_evaluate_functional(self):
        self.mon.sync(quiet=True)
        result = self.mon.evaluate(window="24h")
        self.assertEqual(result["score"] >= 0, True)
        self.assertFalse([g for g in result["gates"] if not g["pass"]],
                         msg=[g for g in result["gates"] if not g["pass"]])
        self.assertTrue(result["functional_pass"])

    def test_cross_project_same_delivery_id_not_overwritten(self):
        self.mon.sync(quiet=True)
        second = self.home / "projects" / "P-test2"
        (second / "board" / "tasks").mkdir(parents=True)
        (second / "agents").mkdir(parents=True)
        (second / "delivery").mkdir(parents=True)
        (second / "PROJECT.json").write_text(json.dumps({
            "project_id": "P-test2", "name": "second", "status": "active",
            "phase": "implementation", "created_at": iso(-3600), "created_by": "A-dsh-lead",
            "updated_at": iso(-60), "version": 1, "goal_key": "test-goal-2",
            "goal": {"statement": "second"}, "policy": {},
        }), encoding="utf-8")
        self.write_delivery("DL-001", "T-001", "A-zcode-w1", "ZL", "verified", "A-dsh-lead")
        # 把同一个 DL-001 写到第二个项目
        (second / "delivery" / "DL-001.json").write_text(
            (self.project / "delivery" / "DL-001.json").read_text(encoding="utf-8"),
            encoding="utf-8")
        self.mon.sync(quiet=True)
        conn = sqlite3.connect(str(self.home / "monitor" / "swarm.db"))
        try:
            n = conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0]
            self.assertEqual(n, 2)
        finally:
            conn.close()

    def test_migration_from_v1_rebuilds_primary_key(self):
        db = self.home / "monitor" / "legacy.db"
        db.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db))
        try:
            conn.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)")
            conn.execute("INSERT INTO meta VALUES('schema_version','1')")
            conn.execute("CREATE TABLE deliveries(project_id TEXT, delivery_id TEXT PRIMARY KEY, task_id TEXT)")
            conn.commit()
        finally:
            conn.close()
        m = mon_mod.Monitor(self.home, db)
        m.init()
        conn = sqlite3.connect(str(db))
        try:
            cols = conn.execute("PRAGMA table_info(deliveries)").fetchall()
            pk = {row[1] for row in cols if row[5]}
            self.assertEqual(pk, {"project_id", "delivery_id"})
            version = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
            self.assertEqual(version, "2")
        finally:
            conn.close()
        self.assertEqual(m.migration, {"from": 1, "to": 2})

    def test_verify_detects_deleted_task(self):
        self.mon.sync(quiet=True)
        (self.project / "board" / "tasks" / "T-001.json").unlink()
        result = self.mon.verify()
        self.assertFalse(result["ok"])
        self.assertTrue(any(p["kind"] == "task_count_mismatch" for p in result["problems"]))

    def test_rebuild_preserves_eval_runs(self):
        self.mon.sync(quiet=True)
        conn = sqlite3.connect(str(self.home / "monitor" / "swarm.db"))
        try:
            conn.execute("INSERT INTO eval_runs(ts,window,score,functional_pass) VALUES(?,?,?,?)",
                         ("2026-11-02T00:00:00Z", "1h", 42.0, 0))
            conn.commit()
        finally:
            conn.close()
        self.mon.sync(rebuild=True, quiet=True)
        conn = sqlite3.connect(str(self.home / "monitor" / "swarm.db"))
        try:
            n = conn.execute("SELECT COUNT(*) FROM eval_runs").fetchone()[0]
            self.assertEqual(n, 1)
        finally:
            conn.close()

    def test_http_health_token_and_bad_limit(self):
        self.mon.sync(quiet=True)
        server = mon_mod.ThreadingHTTPServer(("127.0.0.1", 0), mon_mod.MonitorHTTPHandler)
        server.monitor = self.mon
        server.refresh = 5
        server.token = None
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = "http://127.0.0.1:%d" % server.server_address[1]
        try:
            with urllib.request.urlopen(base + "/health", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
            with urllib.request.urlopen(base + "/api/overview", timeout=10) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(body["ok"])
            server.token = "secret"
            try:
                urllib.request.urlopen(base + "/health", timeout=5)
                self.fail("expected 401")
            except urllib.error.HTTPError as exc:
                self.assertEqual(exc.code, 401)
            req = urllib.request.Request(base + "/health",
                                         headers={"Authorization": "Bearer secret"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
            try:
                urllib.request.urlopen(base + "/api/tasks?limit=abc", timeout=5)
                self.fail("expected 400")
            except urllib.error.HTTPError as exc:
                self.assertEqual(exc.code, 401)
            bad = urllib.request.Request(base + "/api/tasks?limit=abc",
                                         headers={"Authorization": "Bearer secret"})
            try:
                urllib.request.urlopen(bad, timeout=5)
                self.fail("expected 400")
            except urllib.error.HTTPError as exc:
                self.assertEqual(exc.code, 400)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
