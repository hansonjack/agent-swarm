import contextlib
import io
import json
import pathlib
import sqlite3
import sys
import tempfile
import threading
import time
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


class MonitorFixtureMixin(unittest.TestCase):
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


class MonitorFixture(MonitorFixtureMixin):
    """The original v1.7 monitor tests (fixture + 9 happy-path/regression cases)."""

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

    def test_two_verified_deliveries_do_not_duplicate_task(self):
        # Re-verification creates a second verified delivery for the same task;
        # the tasks view must keep exactly one row.
        self.write_delivery("DL-002", "T-001", "A-zcode-w1", "ZL", "verified",
                            "A-dsh-lead")
        self.mon.sync(quiet=True)
        rows = [t for t in self.mon.tasks() if t["task_id"] == "T-001"]
        self.assertEqual(len(rows), 1)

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
            self.assertEqual(version, "3")
        finally:
            conn.close()
        self.assertEqual(m.migration, {"from": 1, "to": 3})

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


# ======================================================================================
# Review M3 (2026-11-02): sync reconciliation — deleted/renamed sources must not
# linger in the derived DB, and a deleted event file must not fail verify forever.
# ======================================================================================

class SyncPruneTests(MonitorFixtureMixin):
    def _table_count(self, table):
        conn = sqlite3.connect(str(self.home / "monitor" / "swarm.db"))
        try:
            return conn.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]
        finally:
            conn.close()

    def test_sync_prunes_agents_deliveries_approvals_notes_and_projects(self):
        self.mon.sync(quiet=True)
        # add an approval record and a note, then sync them in
        (self.project / "approvals").mkdir(parents=True, exist_ok=True)
        (self.project / "board" / "notes").mkdir(parents=True, exist_ok=True)
        (self.project / "approvals" / "AP-T-001.json").write_text(json.dumps({
            "approval_id": "AP-T-001", "project_id": "P-test", "tasks": ["T-001"],
            "requester_agent": "A-dsh-lead", "client": "dsh",
            "asked_at": iso(-300), "expires_at": iso(1800), "status": "asked",
            "decision": None, "answered_by": None, "answered_at": None,
            "version": 1,
        }), encoding="utf-8")
        (self.project / "board" / "notes" / "N-000001.json").write_text(json.dumps({
            "note_id": "N-000001", "project_id": "P-test", "type": "FACT",
            "agent_id": "A-dsh-lead", "client": "dsh", "ts": iso(-200),
            "content": "note for prune test", "version": 1,
        }), encoding="utf-8")
        counts = self.mon.sync(quiet=True)["counts"]
        self.assertEqual(counts["approvals"], 1)
        self.assertEqual(self._table_count("notes"), 1)

        # delete every source; the next sync must reconcile the derived rows away
        (self.project / "agents" / "A-zcode-w1.json").unlink()
        (self.project / "delivery" / "DL-001.json").unlink()
        (self.project / "approvals" / "AP-T-001.json").unlink()
        (self.project / "board" / "notes" / "N-000001.json").unlink()
        (self.project / "board" / "tasks" / "T-001.json").unlink()
        result = self.mon.sync(quiet=True)
        self.assertEqual(result["counts"]["agents"], 1)
        self.assertEqual(result["counts"]["deliveries"], 0)
        self.assertEqual(result["counts"]["approvals"], 0)
        self.assertEqual(result["counts"]["tasks"], 0)
        self.assertEqual(self._table_count("notes"), 0)
        self.assertGreater(result["pruned"]["rows"], 0,
                           msg="M3: sync must report the pruned rows")

        # a whole project disappearing must remove its rows and clients
        import shutil
        shutil.rmtree(str(self.project))
        result = self.mon.sync(quiet=True)
        self.assertEqual(result["counts"]["projects"], 0)
        self.assertEqual(result["pruned"]["projects"], 1)
        for table in ("projects", "agents", "tasks", "claims", "deliveries",
                      "approvals", "notes", "project_clients", "clients"):
            self.assertEqual(self._table_count(table), 0,
                             msg="M3: %s must be empty after the project is deleted" % table)

    def test_verify_tolerates_deleted_event_file(self):
        self.mon.sync(quiet=True)
        events_file = self.project / "board" / "events" / "2026-11-02.jsonl"
        events_file.unlink()
        # before sync: stale (not a hard failure), so verify is not broken forever
        stale_verify = self.mon.verify()
        self.assertTrue(stale_verify["ok"],
                        msg="M3: a deleted event file must be reported as stale, not "
                            "as a permanent verify failure: %r" % (stale_verify["problems"],))
        self.assertTrue(any(item["kind"] == "missing_event_file"
                            for item in stale_verify["stale"]))
        # after sync: the ingest cursor is pruned and verify is fully clean
        self.mon.sync(quiet=True)
        clean = self.mon.verify()
        self.assertTrue(clean["ok"])
        self.assertEqual(clean["stale"], [])
        self.assertEqual(self._table_count("ingest_files"), 0)
        # already-ingested events are kept as history
        self.assertGreaterEqual(self._table_count("events"), 4)


# ======================================================================================
# Review M5: evaluation must not turn missing data into PASS / synthesized scores.
# ======================================================================================

class EmptyEvalTests(unittest.TestCase):
    def _empty_monitor(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = pathlib.Path(tmp.name) / "swarm"
        home.mkdir(parents=True)
        mon = mon_mod.Monitor(home, home / "monitor" / "swarm.db")
        mon.init()
        mon.sync(quiet=True)
        return mon

    def test_empty_home_eval_is_na_not_pass(self):
        mon = self._empty_monitor()
        result = mon.evaluate(window="24h")
        self.assertIsNone(result["score"], msg="M5: no data => no synthesized score")
        self.assertFalse(result["functional_pass"],
                         msg="M5: an empty swarm must not be reported as functional")
        self.assertEqual([g for g in result["gates"] if g["status"] != "na"], [],
                         msg="M5: every gate must be na without data, got %r"
                             % ([(g["key"], g["status"]) for g in result["gates"]],))
        self.assertEqual(result["failures"], [])
        for name, value in result["categories"].items():
            self.assertIsNone(value, msg="M5: category %r must be None, got %r" % (name, value))
        self.assertFalse(result["metrics"]["data_available"])
        self.assertEqual(result["metrics"]["gates_na"],
                         [g["key"] for g in result["gates"]])

    def test_no_deliveries_does_not_synthesize_quality(self):
        # a swarm with tasks but zero deliveries: quality is unknown, not 50
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = pathlib.Path(tmp.name) / "swarm"
        pdir = home / "projects" / "P-empty-000001"
        (pdir / "board" / "tasks").mkdir(parents=True)
        (pdir / "PROJECT.json").write_text(json.dumps({
            "project_id": "P-empty-000001", "name": "no deliveries", "status": "active",
            "phase": "implementation", "created_at": iso(-3600),
            "created_by": "A-dsh-lead", "updated_at": iso(-60), "version": 1,
            "goal": {"statement": "x"}, "policy": {},
        }), encoding="utf-8")
        (pdir / "board" / "tasks" / "T-001.json").write_text(json.dumps({
            "task_id": "T-001", "project_id": "P-empty-000001", "title": "open task",
            "type": "implementation", "status": "ready", "objective": "x",
            "inputs": [], "outputs": [], "dependencies": [], "acceptance_criteria": [],
            "required_capabilities": [], "estimated_cost": 1, "priority": 50,
            "risk_level": "low", "claim": None, "result": None,
            "created_by": "A-dsh-lead", "created_at": iso(-3600),
            "updated_at": iso(-60), "version": 1,
        }), encoding="utf-8")
        mon = mon_mod.Monitor(home, home / "monitor" / "swarm.db")
        mon.init()
        mon.sync(quiet=True)
        result = mon.evaluate(window="24h")
        self.assertIsNone(result["categories"]["quality"],
                          msg="M5: quality without submissions must be n/a, not 50")
        self.assertIn("F4_independent_verify", result["metrics"]["gates_na"])
        self.assertFalse(result["functional_pass"],
                         msg="M5: idle swarm (no claims/completions) cannot be functional")


# ======================================================================================
# Review M4: cached hot path, invalidated by sync; fresh results remain reachable.
# ======================================================================================

class CacheTests(MonitorFixtureMixin):
    def test_overview_and_verify_cache_is_used_and_invalidated_by_sync(self):
        self.mon.sync(quiet=True)
        first = self.mon.overview(use_cache=True)
        second = self.mon.overview(use_cache=True)
        self.assertEqual(first["freshness"]["now"], second["freshness"]["now"],
                         msg="M4: the second cached overview must not recompute")
        time.sleep(1.05)
        cached_after_wait = self.mon.overview(use_cache=True)
        self.assertEqual(cached_after_wait["freshness"]["now"], first["freshness"]["now"],
                         msg="M4: within the TTL the cached snapshot is served")
        self.mon.sync(quiet=True)
        refreshed = self.mon.overview(use_cache=True)
        self.assertNotEqual(refreshed["freshness"]["now"], first["freshness"]["now"],
                            msg="M4: sync must invalidate the cache")

        # verify(use_cache=True) serves the cached snapshot; verify() stays fresh
        cached_verify = self.mon.verify(use_cache=True)
        (self.project / "board" / "events" / "2026-11-02.jsonl").unlink()
        still_cached = self.mon.verify(use_cache=True)
        self.assertEqual(still_cached["stale"], cached_verify["stale"],
                         msg="M4: verify(use_cache=True) must serve the cached result")
        fresh = self.mon.verify()
        self.assertTrue(any(item["kind"] == "missing_event_file"
                            for item in fresh["stale"]),
                        msg="M4: verify() without cache must always be fresh")


# ======================================================================================
# Review M2/P3: bind guard rail, query-token warning, bounded limits, bench command.
# ======================================================================================

class SecurityAndLimitTests(MonitorFixtureMixin):
    def test_bind_policy_requires_token_off_loopback(self):
        check = mon_mod.check_bind_policy
        self.assertTrue(check("127.0.0.1", None)[0])
        self.assertTrue(check("localhost", None)[0])
        ok, _warnings, error = check("0.0.0.0", None)
        self.assertFalse(ok, msg="M2: LAN bind without a token must be refused")
        self.assertIn("--token", error)
        self.assertTrue(check("0.0.0.0", "secret")[0])
        ok, warnings, _error = check("0.0.0.0", None, allow_insecure=True)
        self.assertTrue(ok)
        self.assertTrue(warnings)

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = mon_mod.main(["serve", "--bind", "0.0.0.0", "--no-sync",
                                 "--home", str(self.home)])
        self.assertEqual(code, 2)
        payload = json.loads(out.getvalue().strip().splitlines()[-1])
        self.assertEqual(payload["error"]["code"], "INSECURE_BIND")

    def test_cli_limits_are_bounded(self):
        for bad in ("-5", "0", str(mon_mod.LIMIT_MAX + 1)):
            with self.subTest(limit=bad):
                with contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as caught:
                        mon_mod.main(["tasks", "--limit", bad, "--home", str(self.home)])
                self.assertEqual(caught.exception.code, 2)

    def test_http_limit_bounds_and_query_token_warning(self):
        self.mon.sync(quiet=True)
        server = mon_mod.ThreadingHTTPServer(("127.0.0.1", 0), mon_mod.MonitorHTTPHandler)
        server.monitor = self.mon
        server.refresh = 5
        server.token = "secret"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = "http://127.0.0.1:%d" % server.server_address[1]
        auth = {"Authorization": "Bearer secret"}
        try:
            for bad in ("-1", "0", str(mon_mod.LIMIT_MAX + 1)):
                with self.subTest(limit=bad):
                    req = urllib.request.Request(base + "/api/tasks?limit=" + bad,
                                                 headers=auth)
                    with self.assertRaises(urllib.error.HTTPError) as caught:
                        urllib.request.urlopen(req, timeout=10)
                    self.assertEqual(caught.exception.code, 400)
            req = urllib.request.Request(base + "/api/tasks?limit=1", headers=auth)
            with urllib.request.urlopen(req, timeout=10) as resp:
                self.assertEqual(resp.status, 200)
            # M2: query token still works for one-off curl, but warns
            with urllib.request.urlopen(base + "/api/overview?token=secret",
                                        timeout=10) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn("token-in-query",
                              resp.headers.get("X-Auth-Warning", ""))
            verify_req = urllib.request.Request(base + "/api/verify", headers=auth)
            with urllib.request.urlopen(verify_req, timeout=10) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(body["ok"])
        finally:
            server.shutdown()
            server.server_close()

    def test_clients_include_archived_is_honored(self):
        self.mon.sync(quiet=True)
        self.assertEqual(len(self.mon.clients()), 2)
        project_path = self.project / "PROJECT.json"
        project = json.loads(project_path.read_text(encoding="utf-8"))
        project["status"] = "archived"
        project_path.write_text(json.dumps(project), encoding="utf-8")
        self.mon.sync(quiet=True)
        self.assertEqual(self.mon.clients(), [],
                         msg="P3: archived projects must be excluded from the default "
                             "client roster (include_archived was a no-op before)")
        self.assertEqual(len(self.mon.clients(include_archived=True)), 2)

    def test_bench_command_runs_and_reports_timings(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = mon_mod.main(["bench", "--events", "300", "--json"])
        self.assertEqual(code, 0, msg=out.getvalue())
        payload = json.loads(out.getvalue().strip().splitlines()[-1])
        self.assertTrue(payload["ok"])
        data = payload["data"]
        self.assertEqual(data["events"], 300)
        self.assertEqual(data["counts"]["events"], 300)
        for key in ("sync_ms", "overview_ms", "overview_cached_ms", "eval_ms", "verify_ms"):
            self.assertIsInstance(data[key], (int, float))
            self.assertGreaterEqual(data[key], 0)


class AgentActivityTests(MonitorFixtureMixin):
    """An agent doing non-claim work (publish/verify/approve) is not idle."""

    def add_event(self, eid, etype, ts, agent_id, task_id):
        path = self.project / "board" / "events" / "2026-11-02.jsonl"
        event = {"event_id": eid, "type": etype, "ts": ts,
                 "agent_id": agent_id, "project_id": "P-test",
                 "task_id": task_id, "summary": etype, "details": {}}
        path.write_text(path.read_text(encoding="utf-8") + json.dumps(event) + "\n",
                        encoding="utf-8")

    def agent_row(self, agent_id):
        self.mon.sync(quiet=True)
        return next(a for a in self.mon.agents() if a["agent_id"] == agent_id)

    def test_recent_event_marks_working_without_a_claim(self):
        # A-dsh-lead has no active claim; a recent progress event proves work.
        self.add_event("E-9", "task.progress", iso(-5), "A-dsh-lead", "T-001")
        row = self.agent_row("A-dsh-lead")
        self.assertEqual(row["activity"], "working")
        self.assertEqual(row["activity_basis"], "recent_event")
        self.assertEqual(row["current_task"], "T-001")

    def test_two_active_claims_do_not_duplicate_the_agent_row(self):
        # A coordinator may hold 2 concurrent claims (max_concurrency 2); the
        # agents view must still return exactly one row for that agent.
        self.write_task("T-002", "in_progress", "A-dsh-lead", iso(-1000))
        self.write_task("T-003", "in_progress", "A-dsh-lead", iso(-1000))
        self.write_claim("T-002", 1, "A-zcode-w1", "zcode", "active")
        self.write_claim("T-003", 1, "A-zcode-w1", "zcode", "active")
        self.mon.sync(quiet=True)
        rows = [a for a in self.mon.agents() if a["agent_id"] == "A-zcode-w1"]
        self.assertEqual(len(rows), 1)
        self.assertIn(rows[0]["current_task"], ("T-002", "T-003"))

    def test_heartbeat_alone_does_not_count_as_work(self):
        self.add_event("E-10", "agent.heartbeat", iso(-5), "A-dsh-lead", None)
        row = self.agent_row("A-dsh-lead")
        self.assertEqual(row["activity"], "idle")
        self.assertEqual(row["activity_basis"], "none")

    def test_activity_window_is_configurable(self):
        self.add_event("E-11", "task.progress", iso(-120), "A-dsh-lead", "T-001")
        (self.home / "monitor.config.json").write_text(
            json.dumps({"activity_window_seconds": 30}), encoding="utf-8")
        self.mon = mon_mod.Monitor(self.home, self.home / "monitor" / "swarm.db")
        self.mon.init()
        row = self.agent_row("A-dsh-lead")
        self.assertEqual(row["activity"], "idle",
                         msg="an event older than the configured window is idle")


if __name__ == "__main__":
    unittest.main()
