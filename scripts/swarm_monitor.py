#!/usr/bin/env python3
"""swarm_monitor.py — 蜂群只读观测 / SQLite 索引 / 监控大屏 / skill 评估。

设计约束（见 docs/agent-swarm-monitor-plan.md）：
- 文件是权威，SQLite 只是派生读模型；本脚本绝不写任务板/认领/交付。
- 单写者 ingester，事件按 event_id 幂等，可 rebuild/verify。
- 纯标准库；跨机时只在本机写 DB，不把 SQLite 放共享盘。

常用：
    python scripts/swarm_monitor.py init
    python scripts/swarm_monitor.py sync
    python scripts/swarm_monitor.py watch --interval 10
    python scripts/swarm_monitor.py serve --port 19333
    python scripts/swarm_monitor.py eval --window 1h --json
    python scripts/swarm_monitor.py tasks --project P-xxx --status ready,claimed
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import hmac
import json
import os
import pathlib
import re
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))
import swarmlib as lib  # noqa: E402

SCHEMA_VERSION = 3
DEFAULT_DB = "monitor/swarm.db"
STALE_DEFAULT = 900
DEFAULT_WINDOW = 3600
# M4: HTTP request threads must not re-run expensive aggregates on every poll.
DEFAULT_HTTP_CACHE_SECONDS = 5
# P3: every list endpoint/CLI query is bounded; a negative SQL LIMIT means
# "unlimited" in SQLite, so both ends are validated instead of clamped silently.
LIMIT_MAX = 2000
LOOPBACK_BINDS = {"127.0.0.1", "localhost", "::1", "::ffff:127.0.0.1"}

TASK_STAGE = {
    "proposed": (0, "待发布"),
    "ready": (5, "可认领"),
    "claimed": (15, "已认领"),
    "in_progress": (40, "执行中"),
    "needs_approval": (60, "待审批"),
    "review": (75, "待验收"),
    "completed": (100, "已完成"),
    "blocked": (0, "阻塞"),
    "failed": (0, "失败"),
    "cancelled": (0, "取消"),
    "superseded": (0, "被替代"),
    # v1.10: 持单者报告"无需处理"（不可复现/与已完成工作重复），静默终结。
    "dropped": (0, "无需处理"),
}
TERMINAL_TASK = {"completed", "cancelled", "superseded", "failed", "dropped"}
ACTIVE_CLAIM = {"active"}
WORKING_TASK = {"claimed", "in_progress", "review", "needs_approval"}

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS projects(
  project_id TEXT PRIMARY KEY, name TEXT, status TEXT, phase TEXT, created_by TEXT,
  owner TEXT, created_at TEXT, created_epoch INTEGER, updated_at TEXT,
  updated_epoch INTEGER, version INTEGER, goal_key TEXT, plan_version INTEGER,
  goal_json TEXT, policy_json TEXT, raw_json TEXT,
  planner TEXT, planner_client TEXT, planner_round INTEGER, closure_owner TEXT,
  election_phase TEXT, election_json TEXT);
CREATE TABLE IF NOT EXISTS clients(
  client_id TEXT PRIMARY KEY, host TEXT, first_seen TEXT, first_seen_epoch INTEGER,
  last_seen TEXT, last_seen_epoch INTEGER, agents_count INTEGER, last_event_at TEXT);
CREATE TABLE IF NOT EXISTS project_clients(
  project_id TEXT, client_id TEXT, first_seen TEXT, first_seen_epoch INTEGER,
  last_seen TEXT, last_seen_epoch INTEGER, agent_count INTEGER,
  coordinator_count INTEGER, worker_count INTEGER,
  PRIMARY KEY(project_id, client_id));
CREATE TABLE IF NOT EXISTS agents(
  project_id TEXT, agent_id TEXT, client TEXT, role TEXT, parent_agent TEXT,
  session_id TEXT, status TEXT, capabilities_json TEXT, max_concurrency INTEGER,
  joined_at TEXT, joined_epoch INTEGER, last_seen TEXT, last_seen_epoch INTEGER,
  raw_json TEXT, PRIMARY KEY(project_id, agent_id));
CREATE TABLE IF NOT EXISTS tasks(
  project_id TEXT, task_id TEXT, parent_task_id TEXT, title TEXT, type TEXT,
  status TEXT, priority INTEGER, risk_level TEXT, estimated_cost INTEGER,
  created_by TEXT, created_at TEXT, created_epoch INTEGER, updated_at TEXT,
  updated_epoch INTEGER, version INTEGER, objective TEXT, outputs_json TEXT,
  acceptance_json TEXT, approval_json TEXT, raw_json TEXT,
  PRIMARY KEY(project_id, task_id));
CREATE TABLE IF NOT EXISTS claims(
  project_id TEXT, task_id TEXT, claim_seq INTEGER, agent_id TEXT, client TEXT,
  session_id TEXT, claimed_at TEXT, claimed_epoch INTEGER, lease_until TEXT,
  lease_epoch INTEGER, renewed_at TEXT, renewed_epoch INTEGER, fencing_token TEXT,
  status TEXT, takeover_of TEXT, release_reason TEXT, raw_json TEXT,
  PRIMARY KEY(project_id, task_id, claim_seq));
CREATE TABLE IF NOT EXISTS events(
  event_id TEXT PRIMARY KEY, project_id TEXT, ts TEXT, ts_epoch INTEGER,
  agent_id TEXT, client TEXT, session_id TEXT, type TEXT, task_id TEXT,
  summary TEXT, details_json TEXT, evidence_json TEXT, source_file TEXT,
  ingested_at TEXT);
CREATE INDEX IF NOT EXISTS ix_events_proj_ts ON events(project_id, ts_epoch);
CREATE INDEX IF NOT EXISTS ix_events_agent_ts ON events(agent_id, ts_epoch);
CREATE INDEX IF NOT EXISTS ix_events_task_ts ON events(task_id, ts_epoch);
CREATE INDEX IF NOT EXISTS ix_events_type_ts ON events(type, ts_epoch);
CREATE TABLE IF NOT EXISTS deliveries(
  project_id TEXT, delivery_id TEXT, task_id TEXT, agent_id TEXT,
  status TEXT, submitted_at TEXT, submitted_epoch INTEGER, verified_at TEXT,
  verified_epoch INTEGER, verified_by TEXT, checks_json TEXT, tests_json TEXT,
  artifacts_json TEXT, raw_json TEXT,
  PRIMARY KEY(project_id, delivery_id));
CREATE TABLE IF NOT EXISTS approvals(
  project_id TEXT, approval_id TEXT, tasks_json TEXT,
  requester_agent TEXT, client TEXT, asked_at TEXT, asked_epoch INTEGER,
  expires_at TEXT, expires_epoch INTEGER, status TEXT, decision TEXT,
  answered_by TEXT, answered_at TEXT, answered_epoch INTEGER, note TEXT,
  raw_json TEXT, PRIMARY KEY(project_id, approval_id));
CREATE TABLE IF NOT EXISTS notes(
  project_id TEXT, note_id TEXT, type TEXT, agent_id TEXT, client TEXT,
  ts TEXT, ts_epoch INTEGER, content TEXT, raw_json TEXT,
  PRIMARY KEY(project_id, note_id));
CREATE TABLE IF NOT EXISTS decisions(
  project_id TEXT, decision_id TEXT, title TEXT, status TEXT, agent_id TEXT,
  ts TEXT, ts_epoch INTEGER, raw_json TEXT,
  PRIMARY KEY(project_id, decision_id));
CREATE TABLE IF NOT EXISTS handoffs(
  project_id TEXT, handoff_id TEXT, task_id TEXT, agent_id TEXT, client TEXT,
  ts TEXT, ts_epoch INTEGER, raw_json TEXT,
  PRIMARY KEY(project_id, handoff_id));
CREATE TABLE IF NOT EXISTS pheromone(
  project_id TEXT, signal_id TEXT, kind TEXT, score REAL, agent_id TEXT,
  ts TEXT, ts_epoch INTEGER, raw_json TEXT,
  PRIMARY KEY(project_id, signal_id));
CREATE TABLE IF NOT EXISTS plan_leases(
  project_id TEXT PRIMARY KEY, holder_agent TEXT, client TEXT,
  lease_until TEXT, lease_epoch INTEGER, raw_json TEXT);
CREATE TABLE IF NOT EXISTS ingest_files(
  path TEXT PRIMARY KEY, kind TEXT, size INTEGER, mtime REAL,
  last_offset INTEGER, sha256 TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS eval_runs(
  run_id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, window TEXT,
  project_id TEXT, skill_version TEXT, git_commit TEXT, config_hash TEXT,
  score REAL, functional_pass INTEGER, metrics_json TEXT, failures_json TEXT);
CREATE INDEX IF NOT EXISTS ix_tasks_proj_status ON tasks(project_id, status);
CREATE INDEX IF NOT EXISTS ix_claims_live ON claims(project_id, status, lease_epoch);
CREATE INDEX IF NOT EXISTS ix_claims_agent ON claims(project_id, agent_id, claimed_epoch);
CREATE INDEX IF NOT EXISTS ix_agents_client ON agents(project_id, client, last_seen_epoch);
CREATE INDEX IF NOT EXISTS ix_deliveries_task ON deliveries(task_id, status);
CREATE INDEX IF NOT EXISTS ix_deliveries_proj ON deliveries(project_id, status);
"""

# Views 在 ingest 后再建（表已存在）；放在单独常量便于 rebuild 时执行。
VIEWS_SQL = """
DROP VIEW IF EXISTS v_clients;
CREATE VIEW v_clients AS
SELECT c.client_id, c.host, c.agents_count, c.last_seen, c.last_seen_epoch
FROM clients c;
DROP VIEW IF EXISTS v_swarms;
CREATE VIEW v_swarms AS
SELECT p.project_id, p.name, p.status, p.phase, p.created_at, p.updated_at, p.owner,
       p.goal_key, p.created_epoch, p.planner, p.planner_client, p.planner_round,
       p.closure_owner, p.election_phase, p.election_json,
       (SELECT COUNT(*) FROM tasks t WHERE t.project_id=p.project_id) AS tasks_total,
       (SELECT COUNT(*) FROM tasks t WHERE t.project_id=p.project_id
          AND t.status='completed') AS tasks_done,
       (SELECT GROUP_CONCAT(DISTINCT pc.client_id) FROM project_clients pc
          WHERE pc.project_id=p.project_id) AS clients
FROM projects p;
DROP VIEW IF EXISTS v_tasks_enriched;
CREATE VIEW v_tasks_enriched AS
SELECT t.project_id, t.task_id, t.parent_task_id, t.title, t.type, t.status,
       t.priority, t.risk_level, t.created_at, t.created_epoch,
       t.updated_at, t.updated_epoch, t.created_by,
       ca.client AS created_by_client, ca.role AS created_by_role,
       cl.agent_id AS claimed_by, cl.client AS claimed_by_client, cl.session_id,
       c.claim_seq, c.claimed_at, c.claimed_epoch, c.lease_until, c.lease_epoch,
       c.fencing_token, c.status AS claim_status,
       d.verified_by, d.verified_at, d.verified_epoch,
       d.status AS delivery_status, d.delivery_id
FROM tasks t
LEFT JOIN agents ca ON ca.project_id=t.project_id AND ca.agent_id=t.created_by
LEFT JOIN claims c ON c.project_id=t.project_id AND c.task_id=t.task_id
     AND c.claim_seq = (SELECT MAX(c2.claim_seq) FROM claims c2
                        WHERE c2.project_id=t.project_id AND c2.task_id=t.task_id)
LEFT JOIN agents cl ON cl.project_id=t.project_id AND cl.agent_id=c.agent_id
-- Re-verification legitimately creates a second verified delivery for one task;
-- joining all of them duplicates the task row in the dashboard.
LEFT JOIN deliveries d ON d.rowid=(SELECT d2.rowid FROM deliveries d2
     WHERE d2.project_id=t.project_id AND d2.task_id=t.task_id
       AND d2.status='verified'
     ORDER BY d2.verified_epoch DESC, d2.rowid DESC LIMIT 1)
ORDER BY t.priority DESC, t.created_epoch;
"""


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


def now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def epoch_of(value) -> int | None:
    if value is None or value == "":
        return None
    try:
        dt = lib.parse_ts(value)
    except (TypeError, ValueError):
        return None
    return int(dt.timestamp())


def norm_client(agent_id: str | None, raw_client: str | None, aliases: dict | None = None) -> str:
    aliases = aliases or {}
    raw = (raw_client or "").strip().lower()
    if raw and raw not in {"other", "unknown", "none"}:
        return aliases.get(raw, raw)
    if raw in aliases:
        return aliases[raw]
    # agent_id 形如 A-<client>-<host>[-wN]；client 可能带连字符，取前两段无解时退回第一段。
    aid = (agent_id or "").strip()
    if aid.startswith("A-"):
        rest = aid[2:]
        parts = rest.split("-")
        if parts:
            guess = parts[0].lower()
            if guess in aliases:
                return aliases[guess]
            return guess
    return raw or "unknown"


def jdump(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _median(values):
    vals = sorted(int(v) for v in values if v is not None)
    if not vals:
        return None
    n = len(vals)
    mid = n // 2
    if n % 2:
        return vals[mid]
    return (vals[mid - 1] + vals[mid]) // 2


def count_complete_lines(path: pathlib.Path) -> int:
    """Count newline-terminated lines in *path* without materializing the file."""
    total = 0
    last = b""
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            total += chunk.count(b"\n")
            last = chunk[-1:]
    if last and last != b"\n":
        total += 1
    return total



def read_json_file(path: pathlib.Path):
    return lib.read_json(path)


def load_monitor_config(home: pathlib.Path) -> dict:
    cfg = {"defaults": {}, "monitor": {}}
    try:
        swarm_cfg = lib.load_config(home)
        cfg["swarm"] = swarm_cfg
        cfg["defaults"] = swarm_cfg.get("defaults") or {}
    except Exception:
        cfg["swarm"] = {}
    path = home / "monitor.config.json"
    if path.is_file():
        try:
            doc = read_json_file(path)
            if isinstance(doc, dict):
                cfg["monitor"] = doc
        except Exception:
            pass
    return cfg


def config_get(cfg: dict, dotted: str, default=None):
    cur = cfg
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def stale_seconds(cfg: dict) -> int:
    v = config_get(cfg, "monitor.stale_agent_seconds")
    if v is None:
        v = config_get(cfg, "defaults.agent_stale_seconds", STALE_DEFAULT)
    try:
        return int(v)
    except (TypeError, ValueError):
        return STALE_DEFAULT


ACTIVITY_WINDOW_DEFAULT = 180


def activity_window_seconds(cfg: dict) -> int:
    """How long a non-heartbeat event keeps an agent shown as working.

    A coordinator that publishes progress, verifies a delivery or opens an
    approval is clearly working even when it holds no claim; without this
    window the dashboard calls it ``idle`` (real user report: DSH was
    publishing T-021 while shown as idle).
    """
    v = config_get(cfg, "monitor.activity_window_seconds", ACTIVITY_WINDOW_DEFAULT)
    try:
        v = int(v)
    except (TypeError, ValueError):
        v = ACTIVITY_WINDOW_DEFAULT
    return max(30, min(v, 3600))


def db_path_for(home: pathlib.Path, override: str | None) -> pathlib.Path:
    if override:
        return pathlib.Path(override).expanduser().resolve()
    cfg = load_monitor_config(home)
    p = config_get(cfg, "monitor.db_path")
    if p:
        return pathlib.Path(str(p)).expanduser().resolve()
    return home / DEFAULT_DB


def monitor_home(args) -> pathlib.Path:
    if getattr(args, "home", None):
        home = pathlib.Path(args.home).expanduser().resolve()
    else:
        home = lib.resolve_home(None)
    if not home.exists():
        lib.ensure_home(home)
    return home


# ---------------------------------------------------------------------------
# Monitor 类
# ---------------------------------------------------------------------------


class Monitor:
    def __init__(self, home: pathlib.Path, db_path: pathlib.Path | None = None):
        self.home = pathlib.Path(home)
        self.cfg = load_monitor_config(self.home)
        self.aliases = config_get(self.cfg, "monitor.clients.aliases", {}) or {}
        self.db_path = pathlib.Path(db_path) if db_path else db_path_for(self.home, None)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.exclude_projects = config_get(self.cfg, "monitor.exclude_projects", []) or []
        self.migration = None
        # M4: short-lived response cache for the HTTP/hot paths. Keys are built by
        # the public methods; `sync()` invalidates everything so the page never
        # serves data older than the last successful ingest.
        try:
            self.cache_seconds = float(config_get(
                self.cfg, "monitor.http_cache_seconds", DEFAULT_HTTP_CACHE_SECONDS)
                or DEFAULT_HTTP_CACHE_SECONDS)
        except (TypeError, ValueError):
            self.cache_seconds = DEFAULT_HTTP_CACHE_SECONDS
        self._cache: dict = {}
        self._cache_lock = threading.Lock()

    # -- 缓存 ---------------------------------------------------------------
    def _cache_get(self, key, ttl):
        with self._cache_lock:
            hit = self._cache.get(key)
        if hit is not None and ttl and (time.time() - hit[0]) < float(ttl):
            return True, hit[1]
        return False, None

    def _cache_put(self, key, value):
        with self._cache_lock:
            self._cache[key] = (time.time(), value)

    def clear_cache(self) -> None:
        """Invalidate cached aggregates (called after every sync)."""
        with self._cache_lock:
            self._cache.clear()

    # -- 连接/建库 ---------------------------------------------------------
    def connect(self, readonly: bool = False) -> sqlite3.Connection:
        if readonly:
            conn = sqlite3.connect("file:%s?mode=ro" % self.db_path.as_posix(), uri=True)
        else:
            conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def init(self) -> None:
        conn = self.connect()
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            old = self._schema_version(conn)
            if old is not None and old != SCHEMA_VERSION:
                self._migrate(conn, old)
            else:
                conn.executescript(SCHEMA_SQL)
                conn.executescript(VIEWS_SQL)
                conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('schema_version',?)",
                             (str(SCHEMA_VERSION),))
                conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('home',?)",
                             (str(self.home),))
                conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('db_path',?)",
                             (str(self.db_path),))
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def _schema_version(conn: sqlite3.Connection) -> int | None:
        try:
            row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        except sqlite3.Error:
            return None
        if not row or row[0] in (None, ""):
            return None
        try:
            return int(row[0])
        except (TypeError, ValueError):
            return -1

    def _migrate(self, conn: sqlite3.Connection, old: int) -> None:
        """派生库升级：保留 eval_runs（评分历史），其余重建（数据可重采）。"""
        conn.execute("PRAGMA journal_mode=WAL")
        self._clear(conn, preserve_eval=True)
        conn.executescript(SCHEMA_SQL)
        conn.executescript(VIEWS_SQL)
        conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('schema_version',?)",
                     (str(SCHEMA_VERSION),))
        conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('home',?)",
                     (str(self.home),))
        conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('db_path',?)",
                     (str(self.db_path),))
        conn.commit()
        self.migration = {"from": old, "to": SCHEMA_VERSION}

    def _ensure_ready(self) -> None:
        if not self.db_path.exists():
            self.init()
            return
        conn = self.connect()
        try:
            old = self._schema_version(conn)
            if old is None:
                conn.close()
                self.init()
                return
            if old != SCHEMA_VERSION:
                self._migrate(conn, old)
        finally:
            try:
                conn.close()
            except Exception:
                pass

    # -- 项目遍历 -----------------------------------------------------------
    def iter_project_dirs(self):
        base = self.home / "projects"
        if not base.is_dir():
            return
        for pdir in sorted(base.glob("P-*")):
            if not (pdir / "PROJECT.json").is_file():
                continue
            pid = pdir.name
            if self._excluded(pid):
                continue
            try:
                project = read_json_file(pdir / "PROJECT.json")
            except Exception:
                continue
            if not isinstance(project, dict):
                continue
            yield pid, pdir, project

    def _excluded(self, pid: str) -> bool:
        import fnmatch
        for pattern in self.exclude_projects:
            if fnmatch.fnmatch(pid, str(pattern)):
                return True
        return False

    def _visible_project_ids(self, conn: sqlite3.Connection,
                             include_archived: bool = False) -> list:
        rows = conn.execute("SELECT project_id, status FROM projects").fetchall()
        return [r["project_id"] for r in rows
                if include_archived or r["status"] != "archived"]

    # -- 采集 ---------------------------------------------------------------
    def sync(self, rebuild: bool = False, quiet: bool = False) -> dict:
        self._ensure_ready()
        lock_timeout = 30
        stale_lock = 120
        with lib.lock(self.home, "monitor", timeout=lock_timeout, stale_seconds=stale_lock):
            conn = self.connect()
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                if rebuild:
                    self._clear(conn)
                    conn.executescript(SCHEMA_SQL)
                    conn.executescript(VIEWS_SQL)
                started = time.time()
                counts = {"projects": 0, "agents": 0, "tasks": 0, "claims": 0,
                          "events": 0, "deliveries": 0, "approvals": 0}
                seen_by_project = {}
                event_files_seen = set()
                for pid, pdir, project in self.iter_project_dirs():
                    counts["projects"] += 1
                    seen = self._ingest_project(conn, pid, pdir, project, counts)
                    event_files_seen.update(seen.pop("event_files", set()) or ())
                    seen_by_project[pid] = seen
                # M3: reconciliation — files are authoritative, so rows whose
                # source file disappeared (deleted/renamed project, agent,
                # delivery, approval, note, ...) are pruned instead of lingering
                # forever. Event files only lose their ingest cursor; already
                # ingested events stay as history.
                pruned = self._prune(conn, seen_by_project, event_files_seen)
                self._rebuild_clients(conn)
                totals = {}
                for table, key in (("projects", "projects"), ("agents", "agents"),
                                   ("tasks", "tasks"), ("claims", "claims"),
                                   ("events", "events"), ("deliveries", "deliveries"),
                                   ("approvals", "approvals")):
                    totals[key] = conn.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]
                conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('last_sync_at',?)",
                             (now_iso(),))
                conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('last_sync_epoch',?)",
                             (str(int(time.time())),))
                conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('skill_version',?)",
                             (getattr(lib, "SKILL_VERSION", ""),))
                conn.commit()
                self.clear_cache()
                elapsed = round(time.time() - started, 3)
                migrated = self.migration
                self.migration = None
                result = {"home": str(self.home), "db": str(self.db_path),
                          "rebuild": rebuild, "elapsed_seconds": elapsed,
                          "counts": totals, "last_sync": now_iso(),
                          "migrated": migrated, "pruned": pruned}
                if not quiet:
                    print(json.dumps({"ok": True, "command": "monitor.sync",
                                      "data": result}, ensure_ascii=False), flush=True)
                return result
            finally:
                conn.close()

    def _clear(self, conn: sqlite3.Connection, preserve_eval: bool = True) -> None:
        tables = ["events", "claims", "tasks", "agents", "project_clients",
                  "clients", "projects", "deliveries", "approvals", "notes",
                  "decisions", "handoffs", "pheromone", "plan_leases",
                  "ingest_files", "meta"]
        if not preserve_eval:
            tables.append("eval_runs")
        for table in tables:
            conn.execute("DROP TABLE IF EXISTS %s" % table)
        conn.execute("DROP VIEW IF EXISTS v_clients")
        conn.execute("DROP VIEW IF EXISTS v_swarms")
        conn.execute("DROP VIEW IF EXISTS v_tasks_enriched")

    def _ingest_project(self, conn, pid, pdir, project, counts) -> dict:
        now = now_iso()
        conn.execute(
            "INSERT OR REPLACE INTO projects(project_id,name,status,phase,created_by,owner,"
            "created_at,created_epoch,updated_at,updated_epoch,version,goal_key,plan_version,"
            "goal_json,policy_json,raw_json,planner,planner_client,planner_round,"
            "closure_owner,election_phase,election_json) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (pid, project.get("name"), project.get("status"), project.get("phase"),
             project.get("created_by"), project.get("owner"),
             project.get("created_at"), epoch_of(project.get("created_at")),
             project.get("updated_at"), epoch_of(project.get("updated_at")),
             project.get("version"), project.get("goal_key"), project.get("plan_version"),
             jdump(project.get("goal") or {}), jdump(project.get("policy") or {}),
             jdump(project), project.get("planner"), project.get("planner_client"),
             project.get("planner_round"), project.get("closure_owner"),
             (project.get("election") or {}).get("phase"),
             jdump(project.get("election") or {})))
        tasks = self._ingest_tasks(conn, pid, pdir, counts)
        seen = {"agents": self._ingest_agents(conn, pid, pdir, counts),
                "tasks": set(tasks),
                "claims": self._ingest_claims(conn, pid, pdir, tasks, counts),
                "event_files": self._ingest_events(conn, pid, pdir, counts),
                "deliveries": self._ingest_deliveries(conn, pid, pdir, counts),
                "approvals": self._ingest_approvals(conn, pid, pdir, counts)}
        seen.update(self._ingest_misc(conn, pid, pdir))
        return seen

    def _ingest_agents(self, conn, pid, pdir, counts):
        seen = set()
        adir = pdir / "agents"
        if not adir.is_dir():
            return seen
        for fp in sorted(adir.glob("*.json")):
            try:
                a = read_json_file(fp)
            except Exception:
                continue
            if not isinstance(a, dict):
                continue
            meta = a.get("metadata") if isinstance(a.get("metadata"), dict) else {}
            aid = a.get("agent_id") or fp.stem
            client = norm_client(aid, a.get("client"), self.aliases)
            conn.execute(
                "INSERT OR REPLACE INTO agents(project_id,agent_id,client,role,parent_agent,"
                "session_id,status,capabilities_json,max_concurrency,joined_at,joined_epoch,"
                "last_seen,last_seen_epoch,raw_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (pid, aid, client, meta.get("role"), meta.get("parent_agent"),
                 a.get("session_id"), a.get("status"), jdump(a.get("capabilities") or []),
                 a.get("max_concurrency"), a.get("joined_at"), epoch_of(a.get("joined_at")),
                 a.get("last_seen"), epoch_of(a.get("last_seen")), jdump(a)))
            counts["agents"] += 1
            seen.add(aid)
        return seen

    def _ingest_tasks(self, conn, pid, pdir, counts):
        tdir = pdir / "board" / "tasks"
        tasks = {}
        if not tdir.is_dir():
            return tasks
        for fp in sorted(tdir.glob("*.json")):
            try:
                t = read_json_file(fp)
            except Exception:
                continue
            if not isinstance(t, dict):
                continue
            tid = t.get("task_id") or fp.stem
            tasks[tid] = t
            conn.execute(
                "INSERT OR REPLACE INTO tasks(project_id,task_id,parent_task_id,title,type,status,"
                "priority,risk_level,estimated_cost,created_by,created_at,created_epoch,"
                "updated_at,updated_epoch,version,objective,outputs_json,acceptance_json,"
                "approval_json,raw_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (pid, tid, t.get("parent_task_id"), t.get("title"), t.get("type"),
                 t.get("status"), t.get("priority"), t.get("risk_level"),
                 t.get("estimated_cost"), t.get("created_by"), t.get("created_at"),
                 epoch_of(t.get("created_at")), t.get("updated_at"),
                 epoch_of(t.get("updated_at")), t.get("version"), t.get("objective"),
                 jdump(t.get("outputs") or []), jdump(t.get("acceptance_criteria") or []),
                 jdump(t.get("approval") or {}), jdump(t)))
            counts["tasks"] += 1
        return tasks

    def _claim_row(self, pid, task_id, seq, claim, status=None):
        aid = claim.get("agent_id") or claim.get("claimed_by") or ""
        client = norm_client(aid, claim.get("client"), self.aliases)
        return (pid, task_id, int(seq), aid, client, claim.get("session_id"),
                claim.get("claimed_at"), epoch_of(claim.get("claimed_at")),
                claim.get("lease_until"), epoch_of(claim.get("lease_until")),
                claim.get("renewed_at"), epoch_of(claim.get("renewed_at")),
                claim.get("fencing_token"), status or claim.get("status") or "active",
                claim.get("takeover_of"), claim.get("release_reason"), jdump(claim))

    def _ingest_claims(self, conn, pid, pdir, tasks, counts):
        seen = set()
        cdir = pdir / "board" / "claims"
        if cdir.is_dir():
            for fp in sorted(cdir.rglob("*.json")):
                try:
                    c = read_json_file(fp)
                except Exception:
                    continue
                if not isinstance(c, dict):
                    continue
                tid = c.get("task_id")
                seq = c.get("claim_seq")
                if not tid or seq is None:
                    continue
                row = self._claim_row(pid, tid, seq, c)
                conn.execute(
                    "INSERT OR REPLACE INTO claims(project_id,task_id,claim_seq,agent_id,client,"
                    "session_id,claimed_at,claimed_epoch,lease_until,lease_epoch,renewed_at,"
                    "renewed_epoch,fencing_token,status,takeover_of,release_reason,raw_json) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row)
                seen.add((tid, int(seq)))
                counts["claims"] += 1
        # task JSON 里内嵌的 live claim（claim 文件可能尚未落盘）
        for tid, t in tasks.items():
            claim = t.get("claim")
            if not isinstance(claim, dict) or not claim:
                continue
            seq = claim.get("claim_seq") or claim.get("seq")
            if seq is None:
                try:
                    seq = int(conn.execute(
                        "SELECT COALESCE(MAX(claim_seq),0)+1 FROM claims WHERE project_id=? AND task_id=?",
                        (pid, tid)).fetchone()[0])
                except Exception:
                    seq = 1
            if (tid, int(seq)) in seen:
                continue
            conn.execute(
                "INSERT OR REPLACE INTO claims(project_id,task_id,claim_seq,agent_id,client,"
                "session_id,claimed_at,claimed_epoch,lease_until,lease_epoch,renewed_at,"
                "renewed_epoch,fencing_token,status,takeover_of,release_reason,raw_json) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                self._claim_row(pid, tid, seq, claim, status=claim.get("status") or "active"))
            seen.add((tid, int(seq)))
            counts["claims"] += 1
        return seen

    def _ingest_events(self, conn, pid, pdir, counts):
        seen_files = set()
        edir = pdir / "board" / "events"
        if not edir.is_dir():
            return seen_files
        for fp in sorted(edir.glob("*.jsonl")):
            rel = fp.as_posix()
            seen_files.add(rel)
            prior = conn.execute("SELECT last_offset,size FROM ingest_files WHERE path=?",
                                 (rel,)).fetchone()
            offset = 0
            if prior:
                old_off = int(prior["last_offset"] or 0)
                old_size = int(prior["size"] or 0)
                try:
                    size = fp.stat().st_size
                except OSError:
                    continue
                if size >= old_off and old_size <= size:
                    offset = old_off
            try:
                size = fp.stat().st_size
                with fp.open("rb") as fh:
                    fh.seek(offset)
                    buf = fh.read()
            except OSError:
                continue
            consumed = 0
            # splitlines(keepends=True) 正确处理结尾换行；不完整尾行（无 \n）不推进 offset。
            for raw_line in buf.splitlines(keepends=True):
                if not raw_line.endswith(b"\n"):
                    break
                consumed += len(raw_line)
                raw = raw_line.rstrip(b"\r\n")
                if not raw.strip():
                    continue
                try:
                    text = raw.decode("utf-8-sig")
                except UnicodeDecodeError:
                    text = raw.decode("utf-8", "replace")
                try:
                    e = json.loads(text)
                except ValueError:
                    continue
                if not isinstance(e, dict) or not e.get("event_id"):
                    continue
                ts = e.get("ts")
                aid = e.get("agent_id") or ""
                client = norm_client(aid, e.get("client"), self.aliases)
                conn.execute(
                    "INSERT OR IGNORE INTO events(event_id,project_id,ts,ts_epoch,agent_id,client,"
                    "session_id,type,task_id,summary,details_json,evidence_json,source_file,"
                    "ingested_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (e.get("event_id"), pid, ts, epoch_of(ts), aid, client,
                     e.get("session_id"), e.get("type"), e.get("task_id"), e.get("summary"),
                     jdump(e.get("details") or {}), jdump(e.get("evidence") or []),
                     rel, now_iso()))
                counts["events"] += 1
            new_offset = offset + consumed
            conn.execute(
                "INSERT OR REPLACE INTO ingest_files(path,kind,size,mtime,last_offset,sha256,updated_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (rel, "events", size, fp.stat().st_mtime, new_offset, None, now_iso()))
        return seen_files

    def _ingest_deliveries(self, conn, pid, pdir, counts):
        seen = set()
        ddir = pdir / "delivery"
        if not ddir.is_dir():
            return seen
        for fp in sorted(ddir.glob("*.json")):
            try:
                d = read_json_file(fp)
            except Exception:
                continue
            if not isinstance(d, dict):
                continue
            did = d.get("delivery_id") or fp.stem
            conn.execute(
                "INSERT OR REPLACE INTO deliveries(project_id,delivery_id,task_id,agent_id,status,"
                "submitted_at,submitted_epoch,verified_at,verified_epoch,verified_by,checks_json,"
                "tests_json,artifacts_json,raw_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (pid, did, d.get("task_id"), d.get("agent_id"), d.get("status"),
                 d.get("submitted_at"), epoch_of(d.get("submitted_at")),
                 d.get("verified_at"), epoch_of(d.get("verified_at")), d.get("verified_by"),
                 jdump(d.get("checks") or {}), jdump(d.get("tests") or []),
                 jdump(d.get("artifacts") or []), jdump(d)))
            counts["deliveries"] += 1
            seen.add(did)
        return seen

    def _ingest_approvals(self, conn, pid, pdir, counts):
        seen = set()
        adir = pdir / "approvals"
        if not adir.is_dir():
            return seen
        for fp in sorted(adir.glob("*.json")):
            try:
                a = read_json_file(fp)
            except Exception:
                continue
            if not isinstance(a, dict):
                continue
            aid = a.get("approval_id") or fp.stem
            conn.execute(
                "INSERT OR REPLACE INTO approvals(project_id,approval_id,tasks_json,"
                "requester_agent,client,asked_at,asked_epoch,expires_at,expires_epoch,status,"
                "decision,answered_by,answered_at,answered_epoch,note,raw_json) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (pid, aid, jdump(a.get("tasks") or []), a.get("requester_agent"),
                 norm_client(a.get("requester_agent"), a.get("client"), self.aliases),
                 a.get("asked_at"), epoch_of(a.get("asked_at")), a.get("expires_at"),
                 epoch_of(a.get("expires_at")), a.get("status"), a.get("decision"),
                 a.get("answered_by"), a.get("answered_at"),
                 epoch_of(a.get("answered_at")), a.get("note"), jdump(a)))
            counts["approvals"] += 1
            seen.add(aid)
        return seen

    def _ingest_misc(self, conn, pid, pdir):
        seen = {"notes": set(), "decisions": set(), "handoffs": set(),
                "pheromone": set(), "plan_lease": False}
        # notes
        ndir = pdir / "board" / "notes"
        if ndir.is_dir():
            for fp in sorted(ndir.glob("N-*.json")):
                try:
                    n = read_json_file(fp)
                except Exception:
                    continue
                if not isinstance(n, dict):
                    continue
                nid = n.get("note_id") or fp.stem
                aid = n.get("agent_id") or n.get("author") or ""
                conn.execute(
                    "INSERT OR REPLACE INTO notes(project_id,note_id,type,agent_id,client,ts,"
                    "ts_epoch,content,raw_json) VALUES(?,?,?,?,?,?,?,?,?)",
                    (pid, nid, n.get("type"), aid,
                     norm_client(aid, n.get("client"), self.aliases),
                     n.get("ts"), epoch_of(n.get("ts")),
                     n.get("content") or n.get("summary"), jdump(n)))
                seen["notes"].add(nid)
        for ddir, table, prefix, idkey in (
                (pdir / "decisions", "decisions", "D-", "decision_id"),
                (pdir / "handoffs", "handoffs", "H-", "handoff_id")):
            if not ddir.is_dir():
                continue
            for fp in sorted(ddir.glob("*.json")):
                try:
                    d = read_json_file(fp)
                except Exception:
                    continue
                if not isinstance(d, dict):
                    continue
                did = d.get(idkey) or fp.stem
                aid = d.get("agent_id") or d.get("created_by") or ""
                ts = d.get("ts") or d.get("created_at")
                if table == "decisions":
                    conn.execute(
                        "INSERT OR REPLACE INTO decisions(project_id,decision_id,title,status,"
                        "agent_id,ts,ts_epoch,raw_json) VALUES(?,?,?,?,?,?,?,?)",
                        (pid, did, d.get("title"), d.get("status"), aid, ts,
                         epoch_of(ts), jdump(d)))
                else:
                    conn.execute(
                        "INSERT OR REPLACE INTO handoffs(project_id,handoff_id,task_id,agent_id,"
                        "client,ts,ts_epoch,raw_json) VALUES(?,?,?,?,?,?,?,?)",
                        (pid, did, d.get("task_id"), aid,
                         norm_client(aid, d.get("client"), self.aliases), ts,
                         epoch_of(ts), jdump(d)))
                seen[table].add(did)
        pdir_p = pdir / "board" / "pheromone"
        if pdir_p.is_dir():
            for fp in sorted(pdir_p.glob("*.json")):
                try:
                    p = read_json_file(fp)
                except Exception:
                    continue
                if not isinstance(p, dict):
                    continue
                sid = p.get("signal_id") or fp.stem
                conn.execute(
                    "INSERT OR REPLACE INTO pheromone(project_id,signal_id,kind,score,agent_id,"
                    "ts,ts_epoch,raw_json) VALUES(?,?,?,?,?,?,?,?)",
                    (pid, sid, p.get("kind"), p.get("score"), p.get("agent_id"),
                     p.get("ts"), epoch_of(p.get("ts")), jdump(p)))
                seen["pheromone"].add(sid)
        lease = None
        try:
            lease = lib.read_plan_lease(pdir)
        except Exception:
            lease = None
        if isinstance(lease, dict):
            seen["plan_lease"] = True
            conn.execute(
                "INSERT OR REPLACE INTO plan_leases(project_id,holder_agent,client,lease_until,"
                "lease_epoch,raw_json) VALUES(?,?,?,?,?,?)",
                (pid, lease.get("agent_id") or lease.get("holder_agent"),
                 norm_client(lease.get("agent_id"), lease.get("client"), self.aliases),
                 lease.get("lease_until"), epoch_of(lease.get("lease_until")), jdump(lease)))
        return seen

    # --- M3: 对账 prune ---------------------------------------------------
    # 文件是权威：源文件删除/改名后，DB 里对应的行必须随之消失，否则大屏与
    # 评估会永久虚报（旧 agent/交付/审批/项目一直算在统计里）。
    _PRUNE_ID_TABLES = (
        ("agents", "agent_id", "agents"),
        ("tasks", "task_id", "tasks"),
        ("deliveries", "delivery_id", "deliveries"),
        ("approvals", "approval_id", "approvals"),
        ("notes", "note_id", "notes"),
        ("decisions", "decision_id", "decisions"),
        ("handoffs", "handoff_id", "handoffs"),
        ("pheromone", "signal_id", "pheromone"),
    )
    _PROJECT_SCOPED_TABLES = (
        "agents", "tasks", "claims", "events", "deliveries", "approvals", "notes",
        "decisions", "handoffs", "pheromone", "plan_leases", "project_clients",
        "projects",
    )

    def _prune(self, conn, seen_by_project, event_files_seen):
        """Delete derived rows whose source file no longer exists (M3)."""
        stats = {"projects": 0, "rows": 0, "event_files": 0}
        pids = sorted(seen_by_project)
        if pids:
            placeholders = ",".join("?" for _ in pids)
            for table in self._PROJECT_SCOPED_TABLES:
                cur = conn.execute(
                    "DELETE FROM %s WHERE project_id NOT IN (%s)" % (table, placeholders),
                    pids)
                deleted = max(0, cur.rowcount)
                stats["rows"] += deleted
                if table == "projects":
                    stats["projects"] = deleted
        else:
            for table in self._PROJECT_SCOPED_TABLES:
                cur = conn.execute("DELETE FROM %s" % table)
                deleted = max(0, cur.rowcount)
                stats["rows"] += deleted
                if table == "projects":
                    stats["projects"] = deleted
        for pid in pids:
            seen = seen_by_project.get(pid) or {}
            for table, key, seen_key in self._PRUNE_ID_TABLES:
                ids = sorted(seen.get(seen_key) or ())
                if ids:
                    ph = ",".join("?" for _ in ids)
                    cur = conn.execute(
                        "DELETE FROM %s WHERE project_id=? AND %s NOT IN (%s)"
                        % (table, key, ph), [pid] + ids)
                else:
                    cur = conn.execute("DELETE FROM %s WHERE project_id=?" % table, (pid,))
                stats["rows"] += max(0, cur.rowcount)
            claims = sorted(seen.get("claims") or ())
            if claims:
                clause = " OR ".join("(task_id=? AND claim_seq=?)" for _ in claims)
                params = [pid]
                for task_id, claim_seq in claims:
                    params.extend([task_id, int(claim_seq)])
                cur = conn.execute(
                    "DELETE FROM claims WHERE project_id=? AND NOT (%s)" % clause, params)
            else:
                cur = conn.execute("DELETE FROM claims WHERE project_id=?", (pid,))
            stats["rows"] += max(0, cur.rowcount)
            if not seen.get("plan_lease"):
                cur = conn.execute("DELETE FROM plan_leases WHERE project_id=?", (pid,))
                stats["rows"] += max(0, cur.rowcount)
        # 事件文件被删除/改名：只清 ingest 游标；已入库事件留作历史，verify 不再永久失败。
        if event_files_seen:
            ph = ",".join("?" for _ in event_files_seen)
            cur = conn.execute(
                "DELETE FROM ingest_files WHERE kind='events' AND path NOT IN (%s)" % ph,
                sorted(event_files_seen))
        else:
            cur = conn.execute("DELETE FROM ingest_files WHERE kind='events'")
        stats["event_files"] = max(0, cur.rowcount)
        return stats

    def _rebuild_clients(self, conn):
        conn.execute("DELETE FROM clients")
        conn.execute("DELETE FROM project_clients")
        # agents → client counts / project_clients
        rows = conn.execute("SELECT project_id, client, role, joined_epoch, last_seen_epoch "
                            "FROM agents").fetchall()
        clients = {}
        pclients = {}
        for r in rows:
            cid = r["client"] or "unknown"
            info = clients.setdefault(cid, {"first": None, "last": None, "agents": 0})
            info["agents"] += 1
            for k, v in (("first", r["joined_epoch"]), ("last", r["last_seen_epoch"])):
                if v is None:
                    continue
                cur = info[k]
                if cur is None or (v < cur if k == "first" else v > cur):
                    info[k] = v
            pc = pclients.setdefault((r["project_id"], cid),
                                     {"first": None, "last": None, "agents": 0,
                                      "coord": 0, "worker": 0})
            pc["agents"] += 1
            if r["role"] == "coordinator":
                pc["coord"] += 1
            elif r["role"] == "worker":
                pc["worker"] += 1
            for k, v in (("first", r["joined_epoch"]), ("last", r["last_seen_epoch"])):
                if v is None:
                    continue
                cur = pc[k]
                if cur is None or (v < cur if k == "first" else v > cur):
                    pc[k] = v
        # events/claims 也可能带 client（agent 注册前的历史）
        for r in conn.execute("SELECT project_id, client, ts_epoch FROM events "
                              "WHERE client IS NOT NULL AND client != ''").fetchall():
            cid = r["client"]
            info = clients.setdefault(cid, {"first": None, "last": None, "agents": 0})
            for k, v in (("first", r["ts_epoch"]), ("last", r["ts_epoch"])):
                if v is None:
                    continue
                cur = info[k]
                if cur is None or (v < cur if k == "first" else v > cur):
                    info[k] = v
            pc = pclients.setdefault((r["project_id"], cid),
                                     {"first": None, "last": None, "agents": 0,
                                      "coord": 0, "worker": 0})
            for k, v in (("first", r["ts_epoch"]), ("last", r["ts_epoch"])):
                if v is None:
                    continue
                cur = pc[k]
                if cur is None or (v < cur if k == "first" else v > cur):
                    pc[k] = v
        for cid, info in clients.items():
            conn.execute("INSERT OR REPLACE INTO clients(client_id,host,first_seen,first_seen_epoch,"
                         "last_seen,last_seen_epoch,agents_count,last_event_at) "
                         "VALUES(?,?,?,?,?,?,?,?)",
                         (cid, None, self._iso(info["first"]), info["first"],
                          self._iso(info["last"]), info["last"], info["agents"],
                          self._iso(info["last"])))
        for (pid, cid), pc in pclients.items():
            conn.execute("INSERT OR REPLACE INTO project_clients(project_id,client_id,first_seen,"
                         "first_seen_epoch,last_seen,last_seen_epoch,agent_count,"
                         "coordinator_count,worker_count) VALUES(?,?,?,?,?,?,?,?,?)",
                         (pid, cid, self._iso(pc["first"]), pc["first"],
                          self._iso(pc["last"]), pc["last"], pc["agents"],
                          pc["coord"], pc["worker"]))
        conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('last_clients_rebuild',?)",
                     (now_iso(),))

    @staticmethod
    def _iso(epoch):
        if epoch is None:
            return None
        return _dt.datetime.fromtimestamp(epoch, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # -- 校验 ---------------------------------------------------------------
    def verify(self, use_cache: bool = False, cache_seconds: float | None = None,
               deep: bool = True) -> dict:
        """DB vs files consistency check.

        M4: HTTP/hot callers use ``use_cache=True`` and ``deep=False``
        (``PRAGMA quick_check``) so a dashboard poll never pays the full
        ``integrity_check`` scan; the CLI ``verify`` keeps ``deep=True``.
        M3: a source file that disappeared is reported under ``stale`` (the next
        ``sync`` prunes it) instead of failing ``ok`` forever.
        """
        ttl = self.cache_seconds if cache_seconds is None else float(cache_seconds)
        cache_key = "verify:%d" % (1 if deep else 0)
        if use_cache:
            hit, value = self._cache_get(cache_key, ttl)
            if hit:
                return value
        result = self._verify_uncached(deep=deep)
        if use_cache:
            self._cache_put(cache_key, result)
        return result

    def _verify_uncached(self, deep: bool = True) -> dict:
        conn = self.connect(readonly=True)
        try:
            problems = []
            stale = []
            # 事件行数 vs 文件完整行数（单条 GROUP BY，避免逐文件 N+1 查询）
            event_counts = {r["source_file"]: r["n"] for r in conn.execute(
                "SELECT source_file, COUNT(*) AS n FROM events GROUP BY source_file")}
            for row in conn.execute("SELECT path, last_offset FROM ingest_files WHERE kind='events'"):
                p = self.home / row["path"]
                if not p.is_file():
                    stale.append({"kind": "missing_event_file", "path": row["path"],
                                  "note": "source removed; run sync to prune the ingest cursor"})
                    continue
                db_n = event_counts.get(row["path"], 0)
                try:
                    file_n = count_complete_lines(p)
                except OSError:
                    stale.append({"kind": "unreadable_event_file", "path": row["path"]})
                    continue
                if db_n > file_n:
                    problems.append({"kind": "event_count_exceeds_file",
                                     "path": row["path"], "db": db_n, "file_lines": file_n})
            # tasks / claims 文件数（单条 GROUP BY + 单次目录遍历）
            db_task_counts = {r["project_id"]: r["n"] for r in conn.execute(
                "SELECT project_id, COUNT(*) AS n FROM tasks GROUP BY project_id")}
            file_pids = set()
            for pid, pdir, _p in self.iter_project_dirs():
                file_pids.add(pid)
                tdir = pdir / "board" / "tasks"
                n_files = len(list(tdir.glob("*.json"))) if tdir.is_dir() else 0
                db_t = db_task_counts.get(pid, 0)
                if db_t != n_files:
                    problems.append({"kind": "task_count_mismatch", "project_id": pid,
                                     "db": db_t, "files": n_files})
            # DB 里有、文件里没有的项目：派生数据滞后，sync 会 prune 掉
            db_pids = {r["project_id"] for r in conn.execute(
                "SELECT project_id FROM projects")}
            for pid in sorted(db_pids - file_pids):
                stale.append({"kind": "stale_project", "project_id": pid,
                              "note": "PROJECT.json no longer on disk; run sync to prune"})
            integrity = conn.execute(
                "PRAGMA integrity_check" if deep else "PRAGMA quick_check").fetchone()[0]
            return {"ok": integrity == "ok" and not problems,
                    "integrity": integrity, "deep": bool(deep),
                    "problems": problems, "stale": stale, "db": str(self.db_path)}
        finally:
            conn.close()

    # -- 查询 ---------------------------------------------------------------
    @staticmethod
    def _rows(conn, sql, params=()):
        return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def _freshness(self, conn):
        row = conn.execute("SELECT value FROM meta WHERE key='last_sync_epoch'").fetchone()
        last = int(row[0]) if row and row[0] else None
        lag = int(time.time()) - last if last else None
        return {"last_sync_epoch": last, "lag_seconds": lag,
                "last_sync": self._iso(last), "now": now_iso()}

    def clients(self, include_archived: bool = False) -> list[dict]:
        conn = self.connect(readonly=True)
        try:
            return self._clients(conn, include_archived=include_archived)
        finally:
            conn.close()

    def _clients(self, conn, include_archived: bool = False) -> list[dict]:
        stale = stale_seconds(self.cfg)
        now = int(time.time())
        cap = int(config_get(self.cfg, "defaults.max_agents_per_client", 4) or 4)
        scope, scope_params = "", []
        if not include_archived:
            visible = self._visible_project_ids(conn, include_archived=False)
            if not visible:
                return []
            scope = " AND project_id IN (%s)" % ",".join("?" for _ in visible)
            scope_params = list(visible)
        out = []
        for r in self._rows(conn, "SELECT * FROM clients ORDER BY client_id"):
            active = conn.execute(
                "SELECT COUNT(DISTINCT agent_id) FROM agents WHERE client=?"
                + scope + " AND last_seen_epoch>=?",
                [r["client_id"]] + scope_params + [now - stale]).fetchone()[0]
            total = conn.execute("SELECT COUNT(*) FROM agents WHERE client=?" + scope,
                                 [r["client_id"]] + scope_params).fetchone()[0]
            if total == 0 and active == 0:
                continue
            out.append({"client": r["client_id"], "host": r["host"],
                        "agents": total, "active_agents": active,
                        "capacity": cap, "slots_free": max(0, cap - active),
                        "last_seen": r["last_seen"], "last_seen_epoch": r["last_seen_epoch"]})
        return out

    def swarms(self, include_archived: bool = False) -> list[dict]:
        conn = self.connect(readonly=True)
        try:
            return self._swarms(conn, include_archived=include_archived)
        finally:
            conn.close()

    def _swarms(self, conn, include_archived: bool = False) -> list[dict]:
        swarms = self._rows(conn, "SELECT * FROM v_swarms ORDER BY status='archived', created_epoch DESC")
        out = []
        for s in swarms:
            if s["status"] == "archived" and not include_archived:
                continue
            pid = s["project_id"]
            agents = conn.execute("SELECT COUNT(*) FROM agents WHERE project_id=?", (pid,)).fetchone()[0]
            wip = conn.execute(
                "SELECT COUNT(*) FROM tasks WHERE project_id=? AND status IN "
                "('claimed','in_progress','review','needs_approval')", (pid,)).fetchone()[0]
            counts = {r["status"]: r["n"] for r in conn.execute(
                "SELECT status, COUNT(*) AS n FROM tasks WHERE project_id=? GROUP BY status",
                (pid,))}
            done = counts.get("completed", 0)
            total = sum(n for st, n in counts.items()
                        if st not in ("cancelled", "superseded", "dropped"))
            clients = [c for c in (s["clients"] or "").split(",") if c]
            out.append({"project_id": pid, "name": s["name"], "status": s["status"],
                        "phase": s["phase"], "owner": s["owner"],
                        "clients": clients, "agents": agents, "wip": wip,
                        "tasks_total": total, "tasks_done": done,
                        "progress": round(100.0 * done / total, 1) if total else 0.0,
                        "created_at": s["created_at"], "updated_at": s["updated_at"]})
        return out

    def agents(self, project: str | None = None, client: str | None = None,
               include_stale: bool = True) -> list[dict]:
        conn = self.connect(readonly=True)
        try:
            return self._agents(conn, project=project, client=client,
                                include_stale=include_stale)
        finally:
            conn.close()

    def _agents(self, conn, project: str | None = None, client: str | None = None,
                include_stale: bool = True) -> list[dict]:
        stale = stale_seconds(self.cfg)
        window = activity_window_seconds(self.cfg)
        now = int(time.time())
        # Recent non-heartbeat work: DSH can publish/verify/approve without an
        # active claim, and calling that "idle" contradicts what the dashboard
        # is supposed to show.
        where = ["ts_epoch >= ?",
                 "type NOT IN ('agent.heartbeat','agent.joined',"
                 "'project.created','project.updated')"]
        recent_params = [now - window]
        if project:
            where.append("project_id=?")
            recent_params.append(project)
        if client:
            where.append("client=?")
            recent_params.append(client)
        recent_sql = ("SELECT agent_id, task_id, ts_epoch FROM ("
                      "SELECT agent_id, task_id, ts_epoch, ROW_NUMBER() OVER ("
                      "PARTITION BY agent_id ORDER BY ts_epoch DESC) AS rn "
                      "FROM events WHERE " + " AND ".join(where) + ") "
                      "WHERE rn=1")
        recent = {row["agent_id"]: (row["task_id"], row["ts_epoch"])
                  for row in self._rows(conn, recent_sql, recent_params)}
        sql = ("SELECT a.*, c.task_id, c.claimed_epoch, c.lease_epoch, c.claim_seq, "
               "t.title AS task_title, t.status AS task_status "
               "FROM agents a "
               # A coordinator may legally hold 2 concurrent claims; joining all
               # active claims would duplicate the agent row in /api/agents (and
               # inflate agents_working). Pick exactly one current claim per agent.
               "LEFT JOIN claims c ON c.rowid=(SELECT c2.rowid FROM claims c2 "
               "  WHERE c2.project_id=a.project_id AND c2.agent_id=a.agent_id "
               "  AND c2.status='active' "
               "  ORDER BY c2.claimed_epoch DESC, c2.claim_seq DESC LIMIT 1) "
               "LEFT JOIN tasks t ON t.project_id=c.project_id AND t.task_id=c.task_id "
               "WHERE 1=1")
        params = []
        if project:
            sql += " AND a.project_id=?"
            params.append(project)
        if client:
            sql += " AND a.client=?"
            params.append(client)
        sql += " ORDER BY a.last_seen_epoch DESC, a.agent_id"
        out = []
        for r in self._rows(conn, sql, params):
            last = r["last_seen_epoch"]
            is_stale = bool(last and now - last > stale)
            lease_left = (r["lease_epoch"] - now) if r["lease_epoch"] else None
            recent_task, recent_epoch = recent.get(r["agent_id"], (None, None))
            if is_stale:
                activity, basis = "stale", "stale"
            elif r["task_id"]:
                activity, basis = "working", "claim"
            elif recent_task:
                activity, basis = "working", "recent_event"
            else:
                activity, basis = "idle", "none"
            if r["lease_epoch"] and r["lease_epoch"] < now:
                activity, basis = "lease_expired", "lease_expired"
            if activity == "stale" and not include_stale:
                continue
            current_task = r["task_id"] or recent_task
            out.append({"project_id": r["project_id"], "agent_id": r["agent_id"],
                        "client": r["client"], "role": r["role"],
                        "parent_agent": r["parent_agent"], "status": r["status"],
                        "last_seen": r["last_seen"], "last_seen_epoch": last,
                        "stale": is_stale, "activity": activity,
                        "activity_basis": basis,
                        "current_task": current_task,
                        "task_title": r["task_title"],
                        "task_status": r["task_status"],
                        "recent_task": recent_task,
                        "recent_activity_epoch": recent_epoch,
                        "claimed_epoch": r["claimed_epoch"],
                        "elapsed_seconds": (now - r["claimed_epoch"]) if r["claimed_epoch"] else None,
                        "lease_epoch": r["lease_epoch"], "lease_left_seconds": lease_left,
                        "claim_seq": r["claim_seq"]})
        return out

    def tasks(self, project: str | None = None, status: str | None = None,
              client: str | None = None, agent: str | None = None,
              limit: int = 500) -> list[dict]:
        limit = max(1, min(int(limit), LIMIT_MAX))  # P3: SQLite LIMIT -1 = unlimited
        conn = self.connect(readonly=True)
        try:
            sql = "SELECT * FROM v_tasks_enriched WHERE 1=1"
            params = []
            if project:
                sql += " AND project_id=?"
                params.append(project)
            if status:
                sts = [s.strip() for s in status.split(",") if s.strip()]
                if sts:
                    sql += " AND status IN (%s)" % ",".join("?" for _ in sts)
                    params.extend(sts)
            if client:
                sql += " AND (created_by_client=? OR claimed_by_client=?)"
                params.extend([client, client])
            if agent:
                sql += " AND (created_by=? OR claimed_by=?)"
                params.extend([agent, agent])
            sql += " ORDER BY priority DESC, created_epoch LIMIT ?"
            params.append(int(limit))
            now = int(time.time())
            out = []
            for r in self._rows(conn, sql, params):
                pct, label = TASK_STAGE.get(r["status"], (0, r["status"]))
                r["progress"] = pct
                r["stage_label"] = label
                r["age_seconds"] = (now - r["created_epoch"]) if r["created_epoch"] else None
                r["lease_left_seconds"] = (None if r["status"] in TERMINAL_TASK
                                           else ((r["lease_epoch"] - now) if r["lease_epoch"] else None))
                r["created_by_text"] = "%s / %s" % (r["created_by_client"] or "unknown",
                                                    r["created_by"] or "—")
                r["claimed_by_text"] = ("%s / %s" % (r["claimed_by_client"] or "unknown",
                                                     r["claimed_by"]) if r["claimed_by"] else "—")
                r["verified_by_text"] = r["verified_by"] or "—"
                r["independent_verify"] = bool(
                    r["verified_by"] and r["claimed_by"] and r["verified_by"] != r["claimed_by"])
                out.append(r)
            return out
        finally:
            conn.close()

    def timeline(self, project: str | None = None, agent: str | None = None,
                 client: str | None = None, task: str | None = None,
                 etype: str | None = None, limit: int = 200) -> list[dict]:
        limit = max(1, min(int(limit), LIMIT_MAX))  # P3: SQLite LIMIT -1 = unlimited
        conn = self.connect(readonly=True)
        try:
            sql = "SELECT * FROM events WHERE 1=1"
            params = []
            if project:
                sql += " AND project_id=?"
                params.append(project)
            if agent:
                sql += " AND agent_id=?"
                params.append(agent)
            if client:
                sql += " AND client=?"
                params.append(client)
            if task:
                sql += " AND task_id=?"
                params.append(task)
            if etype:
                types = [t.strip() for t in etype.split(",") if t.strip()]
                sql += " AND type IN (%s)" % ",".join("?" for _ in types)
                params.extend(types)
            sql += " ORDER BY ts_epoch DESC, event_id DESC LIMIT ?"
            params.append(int(limit))
            return self._rows(conn, sql, params)
        finally:
            conn.close()

    def task_counts(self, project: str | None = None) -> dict:
        conn = self.connect(readonly=True)
        try:
            return self._task_counts(conn, project=project)
        finally:
            conn.close()

    def _task_counts(self, conn, project: str | None = None) -> dict:
        sql = "SELECT status, COUNT(*) AS n FROM tasks"
        params = []
        if project:
            sql += " WHERE project_id=?"
            params.append(project)
        sql += " GROUP BY status"
        return {r["status"]: r["n"] for r in self._rows(conn, sql, params)}

    def overview(self, include_archived: bool = False, use_cache: bool = False,
                 cache_seconds: float | None = None) -> dict:
        """Overview payload.

        M4: the whole overview is assembled over a single SQLite connection and
        can be served from the short-lived cache (HTTP default), so a dashboard
        poll no longer opens ~6 connections and re-runs ``verify`` per request.
        """
        ttl = self.cache_seconds if cache_seconds is None else float(cache_seconds)
        key = "overview:%d" % (1 if include_archived else 0)
        if use_cache:
            hit, value = self._cache_get(key, ttl)
            if hit:
                return value
        conn = self.connect(readonly=True)
        try:
            clients = self._clients(conn, include_archived=include_archived)
            swarms = self._swarms(conn, include_archived=include_archived)
            agents = self._agents(conn)
            counts = self._task_counts(conn)
            now = int(time.time())
            stale = stale_seconds(self.cfg)
            expired = conn.execute(
                "SELECT COUNT(*) FROM claims WHERE status='active' AND lease_epoch<?",
                (now,)).fetchone()[0]
            pending_approvals = conn.execute(
                "SELECT COUNT(*) FROM approvals WHERE status NOT IN "
                "('answered','approved','rejected','cancelled','expired')").fetchone()[0]
            dup = conn.execute(
                "SELECT COUNT(*) FROM (SELECT goal_key FROM projects "
                "WHERE status NOT IN ('archived') AND goal_key IS NOT NULL "
                "GROUP BY goal_key HAVING COUNT(*)>1)").fetchone()[0]
            active_clients = sum(1 for c in clients if c["active_agents"] > 0)
            working = sum(1 for a in agents if a["activity"] == "working")
            idle = sum(1 for a in agents if a["activity"] == "idle")
            stale_agents = sum(1 for a in agents if a["activity"] == "stale")
            eval_data = self.evaluate(window="24h", include_archived=include_archived,
                                      use_cache=use_cache, cache_seconds=ttl)
            result = {
                "freshness": self._freshness(conn),
                "clients": clients,
                "swarms": swarms,
                "agents": agents,
                "task_counts": counts,
                "kpi": {
                    "clients_total": len(clients),
                    "clients_active": active_clients,
                    "swarms_total": len(swarms),
                    "agents_total": len(agents),
                    "agents_working": working,
                    "agents_idle": idle,
                    "agents_stale": stale_agents,
                    "wip": sum(counts.get(s, 0) for s in WORKING_TASK),
                    "completed_24h": eval_data["metrics"].get("completed_window", 0),
                    "health_score": eval_data["score"],
                    "health_available": eval_data["score"] is not None,
                    "functional_pass": eval_data["functional_pass"],
                },
                "alerts": {
                    "expired_claims": expired,
                    "pending_approvals": pending_approvals,
                    "blocked_tasks": counts.get("blocked", 0),
                    "duplicate_projects": dup,
                },
                "eval": eval_data,
            }
        finally:
            conn.close()
        if use_cache:
            self._cache_put(key, result)
        return result

    # -- 评估 ---------------------------------------------------------------
    def _window_epochs(self, window: str):
        now = int(time.time())
        if not window or str(window).lower() in ("all", "0"):
            return 0, now, None
        m = re.fullmatch(r"(\d+)([mhd])", str(window).strip().lower())
        if not m:
            return now - DEFAULT_WINDOW, now, DEFAULT_WINDOW
        n = int(m.group(1))
        unit = m.group(2)
        secs = n * {"m": 60, "h": 3600, "d": 86400}[unit]
        return now - secs, now, secs

    def evaluate(self, window: str = "24h", project: str | None = None,
                 include_archived: bool = False, persist: bool = False,
                 use_cache: bool = False, cache_seconds: float | None = None) -> dict:
        """Skill scorecard.

        M5: gates are tri-state (pass/fail/na). A gate with no data to judge is
        ``na`` — never a silent pass — and a category with no observations is
        ``None`` instead of a synthesized 50/100. ``score`` is re-normalized over
        the categories that do have data, and an idle swarm (no substantive
        gate judged) can never report ``functional_pass``.
        M4: ``use_cache=True`` (HTTP) serves the short-lived cached result.
        """
        ttl = self.cache_seconds if cache_seconds is None else float(cache_seconds)
        cache_key = "eval:%s:%s:%d" % (window, project or "",
                                       1 if include_archived else 0)
        if use_cache:
            hit, value = self._cache_get(cache_key, ttl)
            if hit:
                return value
        result = self._evaluate(window=window, project=project,
                                include_archived=include_archived, persist=persist)
        if use_cache:
            self._cache_put(cache_key, result)
        return result

    def _evaluate(self, window: str = "24h", project: str | None = None,
                  include_archived: bool = False, persist: bool = False) -> dict:
        conn = self.connect(readonly=True)
        try:
            start, end, secs = self._window_epochs(window)
            window_hours = (secs / 3600.0) if secs else None
            scope = " AND project_id=?" if project else ""
            sparams = (project,) if project else ()
            # 项目范围
            p_sql = "SELECT project_id, status, policy_json FROM projects"
            p_params = []
            if project:
                p_sql += " WHERE project_id=?"
                p_params.append(project)
            projects = self._rows(conn, p_sql, p_params)
            if not include_archived:
                projects = [p for p in projects if p["status"] != "archived"]
            pids = [p["project_id"] for p in projects]
            placeholders = ",".join("?" for _ in pids) if pids else "NULL"
            active_projects = [p for p in projects if p["status"] in ("active", "paused")]
            active_pids = [p["project_id"] for p in active_projects]
            active_placeholders = ",".join("?" for _ in active_pids) if active_pids else "NULL"
            # 基础指标
            total_clients = conn.execute("SELECT COUNT(*) FROM clients").fetchone()[0]
            active_clients = conn.execute(
                "SELECT COUNT(DISTINCT client) FROM agents WHERE last_seen_epoch>=?",
                (end - stale_seconds(self.cfg),)).fetchone()[0]
            agents_total = conn.execute("SELECT COUNT(*) FROM agents").fetchone()[0]
            agents_working = conn.execute(
                "SELECT COUNT(DISTINCT agent_id) FROM claims WHERE status='active' AND lease_epoch>=?",
                (end,)).fetchone()[0]
            # 任务状态
            tcounts = {r["status"]: r["n"] for r in conn.execute(
                "SELECT status, COUNT(*) AS n FROM tasks WHERE project_id IN (%s) GROUP BY status"
                % placeholders, pids)}
            total_tasks = sum(tcounts.values())
            done_all = tcounts.get("completed", 0)
            wip = sum(tcounts.get(s, 0) for s in WORKING_TASK)
            # 窗口内完成
            completed_window = conn.execute(
                "SELECT COUNT(*) FROM events WHERE type='task.completed' AND ts_epoch>=? "
                "AND ts_epoch<=? AND project_id IN (%s)" % placeholders,
                [start, end] + pids).fetchone()[0]
            throughput = (completed_window / window_hours) if window_hours else None
            # claim 延迟 / 周期
            latency_rows = self._rows(conn,
                "SELECT c.task_id, MIN(c.claimed_epoch) AS first_claim, t.created_epoch "
                "FROM claims c JOIN tasks t ON t.project_id=c.project_id AND t.task_id=c.task_id "
                "WHERE t.project_id IN (%s) AND c.claimed_epoch IS NOT NULL AND t.created_epoch IS NOT NULL "
                "GROUP BY c.task_id" % placeholders, pids)
            latencies = [r["first_claim"] - r["created_epoch"] for r in latency_rows
                         if r["first_claim"] and r["created_epoch"]]
            # 周期：completed 事件 - 首次 claim
            cycle_rows = self._rows(conn,
                "SELECT e.task_id, e.ts_epoch AS completed_epoch, "
                "  (SELECT MIN(c.claimed_epoch) FROM claims c WHERE c.project_id=e.project_id "
                "   AND c.task_id=e.task_id) AS first_claim "
                "FROM events e WHERE e.type='task.completed' AND e.ts_epoch>=? AND e.ts_epoch<=? "
                "AND e.project_id IN (%s)" % placeholders,
                [start, end] + pids)
            cycles = [r["completed_epoch"] - r["first_claim"] for r in cycle_rows
                      if r["completed_epoch"] and r["first_claim"]]
            # 验收延迟 / 一次通过
            del_rows = self._rows(conn,
                "SELECT * FROM deliveries WHERE project_id IN (%s)" % placeholders, pids)
            verified = [d for d in del_rows if d["status"] == "verified"]
            rejected = [d for d in del_rows if d["status"] == "rejected"]
            submitted = [d for d in del_rows if d["status"] in ("verified", "rejected")]
            verify_lat = [d["verified_epoch"] - d["submitted_epoch"] for d in verified
                          if d["verified_epoch"] and d["submitted_epoch"]]
            first_pass = (len(verified) / len(submitted)) if submitted else None
            rework = (len(rejected) / len(submitted)) if submitted else None
            # 独立性
            independent = 0
            cross_client_verify = 0
            for d in verified:
                if d["verified_by"] and d["verified_by"] != d["agent_id"]:
                    independent += 1
                    vc = conn.execute("SELECT client FROM agents WHERE project_id=? AND agent_id=?",
                                      (d["project_id"], d["verified_by"])).fetchone()
                    sc = conn.execute("SELECT client FROM agents WHERE project_id=? AND agent_id=?",
                                      (d["project_id"], d["agent_id"])).fetchone()
                    if vc and sc and vc[0] != sc[0]:
                        cross_client_verify += 1
            independence = (independent / len(verified)) if verified else None
            # 原子性
            conflicts = conn.execute(
                "SELECT COUNT(*) FROM (SELECT project_id, task_id FROM claims WHERE status='active' "
                "GROUP BY project_id, task_id HAVING COUNT(*)>1)").fetchone()[0]
            expired_claims = conn.execute(
                "SELECT COUNT(*) FROM claims WHERE status='active' AND lease_epoch<?",
                (end,)).fetchone()[0]
            active_claims = conn.execute("SELECT COUNT(*) FROM claims WHERE status='active'").fetchone()[0]
            takeovers = conn.execute("SELECT COUNT(*) FROM claims WHERE takeover_of IS NOT NULL").fetchone()[0]
            # 完成闭环（功能闸门只看窗口内完成的任务；历史数据不追溯判红）
            missing_verified = 0
            completed_judged = 0
            for r in conn.execute(
                    "SELECT t.project_id, t.task_id FROM tasks t WHERE t.status='completed' "
                    "AND t.project_id IN (%s) AND t.updated_epoch >= ?"
                    % active_placeholders, active_pids + [start]):
                completed_judged += 1
                n = conn.execute("SELECT COUNT(*) FROM deliveries WHERE project_id=? AND task_id=? "
                                 "AND status='verified'", (r["project_id"], r["task_id"])).fetchone()[0]
                if n == 0:
                    missing_verified += 1
            # 审批
            pending_appr = conn.execute(
                "SELECT COUNT(*) FROM approvals WHERE status NOT IN "
                "('answered','approved','rejected','cancelled','expired')").fetchone()[0]
            multi_active_appr = conn.execute(
                "SELECT COUNT(*) FROM (SELECT project_id FROM approvals WHERE status NOT IN "
                "('answered','approved','rejected','cancelled','expired') "
                "GROUP BY project_id HAVING COUNT(*)>1)").fetchone()[0]
            appr_rows = self._rows(conn,
                "SELECT asked_epoch, answered_epoch FROM approvals WHERE answered_epoch IS NOT NULL")
            appr_lat = [a["answered_epoch"] - a["asked_epoch"] for a in appr_rows
                        if a["answered_epoch"] and a["asked_epoch"]]
            # 重复项目
            dup_projects = conn.execute(
                "SELECT COUNT(*) FROM (SELECT goal_key FROM projects WHERE status!='archived' "
                "AND goal_key IS NOT NULL GROUP BY goal_key HAVING COUNT(*)>1)").fetchone()[0]
            # 扇出
            worker_rows = self._rows(conn,
                "SELECT a.agent_id, a.project_id, a.client, "
                "(SELECT COUNT(*) FROM claims c WHERE c.project_id=a.project_id "
                " AND c.agent_id=a.agent_id) AS n "
                "FROM agents a WHERE a.role='worker'")
            workers_with_claims = sum(1 for w in worker_rows if w["n"] > 0)
            clients_with_workers = len({w["client"] for w in worker_rows})
            fanout_ratio = (workers_with_claims / len(worker_rows)) if worker_rows else None
            # 跨客户端领取
            cross_claims = conn.execute(
                "SELECT COUNT(*) FROM claims c JOIN tasks t ON t.project_id=c.project_id "
                "AND t.task_id=c.task_id JOIN agents ca ON ca.project_id=t.project_id "
                "AND ca.agent_id=t.created_by WHERE c.client != ca.client").fetchone()[0]
            total_claims = conn.execute("SELECT COUNT(*) FROM claims").fetchone()[0]
            cross_claim_ratio = (cross_claims / total_claims) if total_claims else None
            # 截止期 / ETA
            deadlines = []
            remaining = sum(tcounts.get(s, 0) for s in
                            ("ready", "claimed", "in_progress", "review", "needs_approval", "blocked"))
            velocity = throughput if throughput is not None else (done_all / max(1.0, window_hours or 24.0))
            for p in projects:
                policy = {}
                try:
                    policy = json.loads(p["policy_json"] or "{}")
                except ValueError:
                    policy = {}
                dl = policy.get("deadline_at") if isinstance(policy, dict) else None
                dl_epoch = epoch_of(dl)
                eta = None
                on_track = None
                if dl and remaining:
                    if velocity and velocity > 0:
                        eta = int(end + (remaining / velocity) * 3600)
                        on_track = eta <= dl_epoch
                    elif remaining:
                        on_track = False
                deadlines.append({"project_id": p["project_id"], "deadline_at": dl,
                                  "deadline_epoch": dl_epoch, "eta_epoch": eta,
                                  "on_track": on_track})
            overdue = sum(1 for d in deadlines if d["on_track"] is False)
            # 校验（M3: 缺失源文件只计入 stale；M4: 内部评估用 quick_check，完整
            # integrity_check 留给显式 CLI verify）
            v = self.verify(deep=False)
            events_total = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            approvals_total = conn.execute("SELECT COUNT(*) FROM approvals").fetchone()[0]
            has_data = bool(projects) or total_tasks > 0 or events_total > 0 \
                or total_claims > 0 or total_clients > 0
            # 功能闸门（M5: pass / fail / na 三态；没有数据可判 => na，绝不默认 PASS）
            multi_expected = int(config_get(self.cfg, "monitor.eval.expected_clients", 2) or 2)
            expected_fanout = bool(config_get(self.cfg, "monitor.eval.expected_fanout", True))
            independence_target = float(
                config_get(self.cfg, "monitor.eval.independence_target", 0.8) or 0.8)
            gates = []

            def gate(key, name, status, detail):
                status = status if status in ("pass", "fail", "na") else "na"
                # `pass` keeps its legacy meaning ("did not fail") so old readers
                # keep working; `status` exposes the tri-state truth (na ≠ pass).
                gates.append({"key": key, "name": name, "status": status,
                              "pass": status != "fail", "detail": detail})

            # F1 蜂群成形：无项目 => na；客户端数不足以判定多客户端 => na
            if not projects:
                gate("F1_swarm_formed", "蜂群成形", "na",
                     {"reason": "no projects in scope", "expected": multi_expected})
            elif total_clients < multi_expected:
                gate("F1_swarm_formed", "蜂群成形", "na",
                     {"reason": "only %d client(s) registered; %d needed to judge "
                                "multi-client formation" % (total_clients, multi_expected),
                      "active_projects": len(active_projects), "projects": len(projects),
                      "active_clients": active_clients, "total_clients": total_clients,
                      "expected": multi_expected})
            else:
                formed = len(active_projects) >= 1 and active_clients >= multi_expected
                gate("F1_swarm_formed", "蜂群成形", "pass" if formed else "fail",
                     {"active_projects": len(active_projects), "projects": len(projects),
                      "active_clients": active_clients, "total_clients": total_clients,
                      "expected": multi_expected})
            # F2 原子认领：没有 claim 时无从判定
            if total_claims == 0:
                gate("F2_atomic_claims", "原子认领", "na",
                     {"reason": "no claims yet", "conflicts": conflicts})
            else:
                gate("F2_atomic_claims", "原子认领",
                     "pass" if conflicts == 0 else "fail", {"conflicts": conflicts})
            # F3 验证闭环：窗口内没有已完成任务时无从判定
            if completed_judged == 0:
                gate("F3_verified_completion", "验证闭环", "na",
                     {"reason": "no completed tasks in the window",
                      "scope": "active_projects_completed_in_window"})
            else:
                gate("F3_verified_completion", "验证闭环",
                     "pass" if missing_verified == 0 else "fail",
                     {"completed_without_verified": missing_verified,
                      "completed_judged": completed_judged,
                      "scope": "active_projects_completed_in_window",
                      "active_projects": len(active_projects)})
            # F4 独立验收：没有已验收交付时无从判定
            if not verified:
                gate("F4_independent_verify", "独立验收", "na",
                     {"reason": "no verified deliveries in scope"})
            else:
                gate("F4_independent_verify", "独立验收",
                     "pass" if (independence is not None
                                and independence >= independence_target) else "fail",
                     {"ratio": independence, "target": independence_target})
            # F5 去重：少于 2 个项目时无从判定
            if len(projects) < 2:
                gate("F5_no_duplicates", "去重", "na",
                     {"duplicate_projects": dup_projects,
                      "reason": "fewer than 2 projects in scope"})
            else:
                gate("F5_no_duplicates", "去重",
                     "pass" if dup_projects == 0 else "fail",
                     {"duplicate_projects": dup_projects})
            # F6 审批单点：没有审批记录时无从判定
            if approvals_total == 0:
                gate("F6_single_approval", "审批单点", "na",
                     {"reason": "no approval records"})
            else:
                gate("F6_single_approval", "审批单点",
                     "pass" if multi_active_appr == 0 else "fail",
                     {"projects_with_multiple_active": multi_active_appr})
            # F7 事件一致性：无事件 => na；删除事件源文件只记 stale，不算失败
            if events_total == 0:
                gate("F7_event_consistency", "事件一致性", "na",
                     {"reason": "no events ingested", "stale": v.get("stale") or []})
            else:
                gate("F7_event_consistency", "事件一致性",
                     "pass" if v["ok"] else "fail", v["problems"][:3])
            # F8 扇出有效：配置未要求 => na；完全没有数据 => na；有数据却无 worker => fail
            if not expected_fanout:
                gate("F8_fanout", "扇出有效", "na",
                     {"reason": "fan-out not expected by config"})
            elif not worker_rows:
                gate("F8_fanout", "扇出有效", "na" if not has_data else "fail",
                     {"workers": 0, "reason": "no worker agents registered"})
            else:
                gate("F8_fanout", "扇出有效",
                     "pass" if workers_with_claims > 0 else "fail",
                     {"workers": len(worker_rows), "workers_with_claims": workers_with_claims,
                      "clients_with_workers": clients_with_workers})
            status_of = {g["key"]: g["status"] for g in gates}
            judged = [g for g in gates if g["status"] != "na"]
            passed_gates = [g for g in gates if g["status"] == "pass"]
            failed_gates = [g for g in gates if g["status"] == "fail"]
            substantive = {"F2_atomic_claims", "F3_verified_completion", "F4_independent_verify"}
            substantive_judged = [g for g in gates
                                  if g["key"] in substantive and g["status"] != "na"]
            functional_score = (100.0 * len(passed_gates) / len(judged)) if judged else None
            # 空转蜂群（无任何实质闸门被判定）不能拿"功能通过"
            functional_pass = (
                not failed_gates
                and status_of.get("F1_swarm_formed") == "pass"
                and any(g["status"] == "pass" for g in substantive_judged))

            # 分类分数：缺观测的分类为 None（不合成 50/100），总分按可用分类重新归一
            def _weighted(components):
                items = [(w, value) for w, value in components if value is not None]
                total = sum(w for w, _ in items)
                if total <= 0:
                    return None
                return sum(w * value for w, value in items) / total

            queue_score = None
            if latencies:
                queue_score = max(0.0, min(100.0, 100.0 - _median(latencies) / 6.0))  # 600s -> 0
            cycle_score = None
            if cycles:
                cycle_score = max(0.0, min(100.0, 100.0 - _median(cycles) / 72.0))  # 2h -> ~0
            flow_score = _weighted([(0.5, queue_score), (0.5, cycle_score)])
            quality_score = None if first_pass is None else 100.0 * first_pass
            independence_score = None if independence is None else 100.0 * independence
            cross_score = None if cross_claim_ratio is None else 100.0 * cross_claim_ratio
            fanout_score = (100.0 * fanout_ratio
                            if expected_fanout and fanout_ratio is not None else None)
            collaboration_score = _weighted([(0.4, independence_score),
                                              (0.3, cross_score),
                                              (0.3, fanout_score)])
            time_score = None
            if deadlines:
                time_score = 100.0 * (sum(1 for d in deadlines if d["on_track"] is not False)
                                      / len(deadlines))
            weights = {"functional": 0.30, "flow": 0.25, "quality": 0.20,
                       "collaboration": 0.15, "timeliness": 0.10}
            raw_categories = {"functional": functional_score, "flow": flow_score,
                              "quality": quality_score,
                              "collaboration": collaboration_score,
                              "timeliness": time_score}
            available = {k: value for k, value in raw_categories.items()
                         if value is not None}
            total_weight = sum(weights[k] for k in available)
            score = (round(sum(weights[k] * value for k, value in available.items())
                           / total_weight, 1) if total_weight > 0 else None)
            metrics = {
                "window": window, "window_seconds": secs,
                "clients_total": total_clients, "clients_active": active_clients,
                "agents_total": agents_total, "agents_working": agents_working,
                "tasks_total": total_tasks, "completed_total": done_all,
                "completed_window": completed_window,
                "completed_judged": completed_judged,
                "throughput_per_hour": throughput,
                "wip": wip, "remaining": remaining,
                "claim_latency_p50": _median(latencies),
                "cycle_time_p50": _median(cycles),
                "verify_latency_p50": _median(verify_lat),
                "submitted": len(submitted), "verified": len(verified),
                "rejected": len(rejected), "first_pass_ratio": first_pass,
                "rework_ratio": rework,
                "independent_verify_ratio": independence,
                "cross_client_verify": cross_client_verify,
                "conflicting_active_claims": conflicts,
                "expired_active_claims": expired_claims,
                "active_claims": active_claims, "takeovers": takeovers,
                "completed_without_verified": missing_verified,
                "duplicate_projects": dup_projects,
                "pending_approvals": pending_appr,
                "approval_latency_p50": _median(appr_lat),
                "workers": len(worker_rows), "workers_with_claims": workers_with_claims,
                "clients_with_workers": clients_with_workers,
                "fanout_utilization": fanout_ratio,
                "cross_client_claim_ratio": cross_claim_ratio,
                "deadlines": deadlines, "overdue_projects": overdue,
                "eta_hours": round(remaining / velocity, 2) if velocity and remaining else None,
                # M5: 数据可得性（na/缺数据不是 0 分，也不是满分）
                "data_available": bool(has_data),
                "events_total": events_total, "approvals_total": approvals_total,
                "functional_judged": len(judged),
                "gates_na": [g["key"] for g in gates if g["status"] == "na"],
                "gates_failed": [g["key"] for g in failed_gates],
                "score_categories": sorted(available),
            }
            result = {
                "ok": True, "generated_at": now_iso(), "score": score,
                "functional_pass": functional_pass,
                "categories": {key: (round(value, 1) if value is not None else None)
                               for key, value in raw_categories.items()},
                "gates": gates,
                "failures": failed_gates,
                "metrics": metrics,
                "verify": v,
            }
            if persist:
                conn.close()
                wconn = self.connect()
                try:
                    wconn.execute(
                        "INSERT INTO eval_runs(ts,window,project_id,skill_version,git_commit,"
                        "config_hash,score,functional_pass,metrics_json,failures_json) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (now_iso(), window, project, getattr(lib, "SKILL_VERSION", ""),
                         self._git_commit(), self._config_hash(), score,
                         1 if functional_pass else 0,
                         jdump(metrics), jdump(result["failures"])))
                    wconn.commit()
                finally:
                    wconn.close()
                conn = None
            return result
        finally:
            if conn is not None:
                conn.close()

    def _config_hash(self) -> str:
        try:
            raw = (self.home / "swarm.config.json").read_bytes()
        except OSError:
            raw = b""
        return hashlib.sha256(raw).hexdigest()[:16]

    def _git_commit(self) -> str | None:
        try:
            out = subprocess.run(
                ["git", "-C", str(_SCRIPT_DIR.parent), "rev-parse", "--short", "HEAD"],
                capture_output=True, text=True, timeout=3, check=False)
            value = (out.stdout or "").strip()
            return value if out.returncode == 0 and value else None
        except (OSError, subprocess.SubprocessError):
            return None


# ---------------------------------------------------------------------------
# 大屏（纯标准库、内联 HTML/JS，无 CDN）
# ---------------------------------------------------------------------------

DASHBOARD_HTML = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>Agent-Swarm Monitor</title>
<style>
:root{--bg:#0e1117;--panel:#161b22;--line:#30363d;--fg:#e6edf3;--muted:#8b949e;
--green:#3fb950;--yellow:#d29922;--red:#f85149;--blue:#58a6ff;--purple:#bc8cff}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);
font:13px/1.45 -apple-system,"Segoe UI",Roboto,"Microsoft YaHei",sans-serif}
header{display:flex;flex-wrap:wrap;gap:10px;align-items:center;padding:10px 16px;
border-bottom:1px solid var(--line);background:#0d1117;position:sticky;top:0;z-index:5}
h1{font-size:15px;margin:0 8px 0 0}.muted{color:var(--muted)}.pill{padding:2px 8px;border:1px solid var(--line);
border-radius:20px;color:var(--muted);font-size:12px}.pill b{color:var(--fg)}
nav{display:flex;gap:6px;padding:8px 16px;border-bottom:1px solid var(--line);flex-wrap:wrap}
nav button{background:transparent;color:var(--muted);border:1px solid transparent;padding:5px 12px;
border-radius:6px;cursor:pointer}nav button.on{background:#1f6feb33;color:var(--blue);border-color:#1f6feb66}
main{padding:14px 16px 40px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:10px}
.card .k{color:var(--muted);font-size:12px}.card .v{font-size:22px;font-weight:600;margin-top:2px}
.card .s{font-size:11px;color:var(--muted)}section{display:none}section.on{display:block}
h2{font-size:14px;margin:16px 0 8px;color:#c9d1d9}
table{width:100%;border-collapse:collapse;background:var(--panel);border:1px solid var(--line);
border-radius:8px;overflow:hidden;margin-bottom:14px}
th,td{padding:6px 8px;border-bottom:1px solid #21262d;text-align:left;vertical-align:top;font-size:12px}
th{background:#1c2128;color:var(--muted);font-weight:500;position:sticky;top:0}
tr:hover td{background:#1c2128}tr.click{cursor:pointer}
.tag{display:inline-block;padding:1px 6px;border-radius:10px;font-size:11px;border:1px solid var(--line)}
.green{color:var(--green)}.yellow{color:var(--yellow)}.red{color:var(--red)}
.blue{color:var(--blue)}.purple{color:var(--purple)}
.bar{height:6px;background:#21262d;border-radius:4px;overflow:hidden;min-width:70px}
.bar>i{display:block;height:100%;background:var(--blue)}
.row{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin:8px 0}
input,select,button{background:#0d1117;color:var(--fg);border:1px solid var(--line);
border-radius:6px;padding:5px 8px;font-size:12px}button{cursor:pointer}
button:hover{border-color:#58a6ff66}pre{background:#0d1117;border:1px solid var(--line);border-radius:8px;
padding:10px;overflow:auto;max-height:480px;font-size:11px}
.warn{color:var(--yellow)}.err{color:var(--red)}.chips{display:flex;gap:6px;flex-wrap:wrap}
.chip{border:1px solid var(--line);border-radius:14px;padding:2px 9px;font-size:12px}
.chip b{color:var(--green)}.score{font-size:30px;font-weight:700}
.gate{padding:6px 8px;border:1px solid var(--line);border-radius:6px;margin:4px 0}
</style></head><body>
<header>
  <h1>Agent-Swarm Monitor</h1>
  <span class="pill">sync <b id="sync">—</b></span>
  <span class="pill">lag <b id="lag">—</b></span>
  <span class="pill">health <b id="health">—</b></span>
  <span class="muted" style="margin-left:auto" id="err"></span>
</header>
<nav>
  <button data-tab="projects" class="on">项目</button>
  <button data-tab="overview">总览</button>
  <button data-tab="swarms">蜂群</button>
  <button data-tab="agents">Agents</button>
  <button data-tab="tasks">任务</button>
  <button data-tab="timeline">时间线</button>
  <button data-tab="eval">评估</button>
</nav>
<main>
<section id="projects" class="on">
  <h2>项目列表（每个 /agent-swarm 目标 = 一个项目；同目标文本自动汇合）</h2>
  <table><thead><tr><th>项目</th><th>状态</th><th>阶段</th><th>参与客户端</th><th>Agents</th>
  <th>WIP</th><th>任务 完成/总</th><th>进度</th><th>创建</th></tr></thead>
  <tbody id="projects-body"></tbody></table>
  <div id="project-detail" style="display:none;margin-top:18px"></div>
</section>
<section id="overview">
  <div class="grid" id="kpi"></div>
  <h2>客户端</h2><div class="chips" id="clients"></div>
  <h2>蜂群</h2><table><thead><tr><th>蜂群</th><th>状态</th><th>阶段</th><th>参与客户端</th>
  <th>Agents</th><th>完成/总</th><th>进度</th></tr></thead><tbody id="swarms-overview"></tbody></table>
  <h2>告警</h2><div class="chips" id="alerts"></div>
</section>
<section id="swarms">
  <h2>蜂群</h2><table><thead><tr><th>蜂群</th><th>状态</th><th>阶段</th><th>参与客户端</th>
  <th>Agents</th><th>WIP</th><th>完成/总</th><th>进度</th><th>创建</th></tr></thead>
  <tbody id="swarms-body"></tbody></table>
</section>
<section id="agents">
  <h2>Agents（当前在干嘛）</h2>
  <div class="row"><label class="muted">客户端 <input id="agent-client" placeholder="dsh"/></label>
  <label class="muted">项目 <input id="agent-project" placeholder="P-..."/></label>
  <button onclick="loadAgents()">过滤</button></div>
  <table><thead><tr><th>Agent</th><th>项目</th><th>客户端</th><th>角色</th><th>父 Agent</th>
  <th>状态</th><th>当前任务</th><th>已持续</th><th>租约剩余</th><th>last_seen</th></tr></thead>
  <tbody id="agents-body"></tbody></table>
</section>
<section id="tasks">
  <h2>任务池</h2>
  <div class="row">
    <label class="muted">项目 <input id="task-project" placeholder="P-..."/></label>
    <label class="muted">状态 <select id="task-status">
      <option value="">全部</option><option>ready</option><option>claimed</option>
      <option>in_progress</option><option>review</option><option>needs_approval</option>
      <option>blocked</option><option>completed</option><option>failed</option></select></label>
    <label class="muted">客户端 <input id="task-client" placeholder="dsh"/></label>
    <label class="muted">Agent <input id="task-agent" placeholder="A-..."/></label>
    <button onclick="loadTasks()">过滤</button>
  </div>
  <table><thead><tr><th>项目</th><th>任务</th><th>状态/进度</th><th>优先级</th><th>创建（派发）</th>
  <th>领取</th><th>验收</th><th>租约</th><th>年龄</th><th>父任务</th></tr></thead>
  <tbody id="tasks-body"></tbody></table>
</section>
<section id="timeline">
  <h2>时间线</h2>
  <div class="row">
    <label class="muted">项目 <input id="tl-project" placeholder="P-..."/></label>
    <label class="muted">客户端 <input id="tl-client" placeholder="dsh"/></label>
    <label class="muted">Agent <input id="tl-agent" placeholder="A-..."/></label>
    <label class="muted">任务 <input id="tl-task" placeholder="T-..."/></label>
    <button onclick="loadTimeline()">过滤</button>
  </div>
  <table><thead><tr><th>项目</th><th>时间</th><th>类型</th><th>客户端</th><th>Agent</th><th>任务</th><th>摘要</th></tr></thead>
  <tbody id="timeline-body"></tbody></table>
</section>
<section id="eval">
  <h2>Skill 评估</h2>
  <div class="row"><span class="muted">窗口</span>
    <select id="eval-window"><option>15m</option><option>1h</option><option selected>24h</option><option>7d</option></select>
    <button onclick="loadEval()">刷新</button><span id="eval-score" class="score">—</span></div>
  <div class="grid" id="eval-cats"></div>
  <h2>功能闸门（任一失败 = skill 异常）</h2><div id="eval-gates"></div>
  <h2>指标</h2><pre id="eval-metrics"></pre>
</section>
</main>
<script>
const REFRESH = __REFRESH__;
const $ = s => document.querySelector(s);
const esc = v => String(v==null?'':v).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const CACHE = {agents: [], tasks: []};
async function api(path){const r=await fetch(path); if(!r.ok) throw new Error(r.status+' '+path); return (await r.json()).data;}
function fmtDur(s){ if(s==null) return '—'; s=Math.max(0,Math.floor(s)); const d=Math.floor(s/86400),
 h=Math.floor(s%86400/3600), m=Math.floor(s%3600/60); return d?`${d}d ${h}h`:h?`${h}h ${m}m`:`${m}m`; }
function fmtTime(s){ if(!s) return '—';
 const d=new Date(s); if(isNaN(d.getTime())) return String(s).replace('T',' ').replace('Z','');
 const p=n=>String(n).padStart(2,'0');
 const off=-d.getTimezoneOffset(), sign=off>=0?'+':'-', a=Math.abs(off);
 return `${d.getFullYear()}-${p(d.getMonth()+1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())} ${sign}${p(Math.floor(a/60))}:${p(a%60)}`; }
function badge(v){const ok=['completed','verified','active','working','idle'].includes(v)?'green':
 (['blocked','failed','rejected','stale','lease_expired','needs_approval'].includes(v)?'red':'yellow');
 return `<span class="tag ${ok}">${esc(v||'—')}</span>`;}
function projectCell(pid){if(!pid) return '—';
 return `<a href="#" onclick="event.preventDefault();event.stopPropagation();openProject('${esc(pid)}')">${esc(pid)}</a>`;}
function progressBar(p){return `<div class="bar"><i style="width:${Math.max(0,Math.min(100,p||0))}%"></i></div>`;}
document.querySelectorAll('nav button').forEach(b=>b.onclick=()=>{
 document.querySelectorAll('nav button').forEach(x=>x.classList.remove('on'));
 b.classList.add('on'); document.querySelectorAll('main section').forEach(s=>s.classList.remove('on'));
 $('#'+b.dataset.tab).classList.add('on');
});
async function loadOverview(){try{const d=await api('/api/overview');
 $('#sync').textContent=fmtTime(d.freshness.last_sync); $('#lag').textContent=d.freshness.lag_seconds==null?'—':d.freshness.lag_seconds+'s';
 $('#health').textContent=d.kpi.health_available===false||d.kpi.health_score==null?'—':d.kpi.health_score;
 $('#kpi').innerHTML=[['客户端',d.kpi.clients_active+'/'+d.kpi.clients_total],['蜂群',d.kpi.swarms_total],
  ['Agent 工作/空闲/过期',d.kpi.agents_working+'/'+d.kpi.agents_idle+'/'+d.kpi.agents_stale],
  ['WIP',d.kpi.wip],['24h 完成',d.kpi.completed_24h],
  ['健康分',d.kpi.health_available===false||d.kpi.health_score==null?'n/a':d.kpi.health_score]]
  .map(([k,v])=>`<div class="card"><div class="k">${k}</div><div class="v">${v}</div></div>`).join('');
 $('#clients').innerHTML=d.clients.map(c=>`<span class="chip">${esc(c.client)} <b>${c.active_agents}</b>/${c.agents} <span class="muted">cap ${c.capacity}</span></span>`).join('')||'<span class="muted">暂无客户端</span>';
 $('#swarms-overview').innerHTML=d.swarms.map(s=>`<tr><td>${esc(s.name)}<br><span class="muted">${esc(s.project_id)}</span></td>
  <td>${badge(s.status)}</td><td>${esc(s.phase)}</td><td>${s.clients.map(esc).join(', ')}</td>
  <td>${s.agents}</td><td>${s.tasks_done}/${s.tasks_total}</td>
  <td>${progressBar(s.progress)}<span class="muted">${s.progress}%</span></td></tr>`).join('');
 const a=d.alerts; $('#alerts').innerHTML=[['过期 claim',a.expired_claims],['待审批',a.pending_approvals],
  ['阻塞任务',a.blocked_tasks],['重复项目',a.duplicate_projects]].map(([k,v])=>
  `<span class="chip">${k} <b class="${v?'red':'green'}">${v}</b></span>`).join('');
}catch(e){$('#err').textContent='overview: '+e.message;}}
async function loadSwarms(){try{const d=await api('/api/swarms');$('#swarms-body').innerHTML=d.map(s=>
 `<tr><td>${esc(s.name)}<br><span class="muted">${esc(s.project_id)}</span></td><td>${badge(s.status)}</td>
 <td>${esc(s.phase)}</td><td>${s.clients.map(esc).join(', ')}</td><td>${s.agents}</td><td>${s.wip}</td>
 <td>${s.tasks_done}/${s.tasks_total}</td><td>${progressBar(s.progress)}<span class="muted">${s.progress}%</span></td>
 <td>${fmtTime(s.created_at)}</td></tr>`).join('');}catch(e){$('#err').textContent='swarms: '+e.message;}}
let CURRENT_PROJECT = null;
async function loadProjects(){try{const d=await api('/api/swarms');
 $('#projects-body').innerHTML=d.map(s=>`<tr class="click" onclick="openProject('${esc(s.project_id)}')">
 <td>${esc(s.name)}<br><span class="muted">${esc(s.project_id)}</span></td><td>${badge(s.status)}</td>
 <td>${esc(s.phase)}</td><td>${s.clients.map(esc).join(', ')}</td><td>${s.agents}</td><td>${s.wip}</td>
 <td>${s.tasks_done}/${s.tasks_total}</td><td>${progressBar(s.progress)}<span class="muted">${s.progress}%</span></td>
 <td>${fmtTime(s.created_at)}</td></tr>`).join('')||'<tr><td colspan="9" class="muted">暂无项目</td></tr>';
 if(CURRENT_PROJECT) await openProject(CURRENT_PROJECT,true);
}catch(e){$('#err').textContent='projects: '+e.message;}}
async function openProject(pid,keep){CURRENT_PROJECT=pid;
 try{
 const sw=(await api('/api/swarms')).find(x=>x.project_id===pid)||{};
 const tasks=await api('/api/tasks?project='+encodeURIComponent(pid)+'&limit=500');
 const agents=await api('/api/agents?project='+encodeURIComponent(pid));
 CACHE.projectTasks=tasks; CACHE.projectAgents=agents;
 const box=$('#project-detail'); box.style.display='block';
 box.innerHTML=`<div class="row" style="align-items:center"><h2 style="margin:0">${esc(sw.name||pid)}</h2>
  <button onclick="closeProject()">关闭</button></div>
  <div class="chips">${badge(sw.status)}<span class="chip">${esc(pid)}</span>
  <span class="chip">阶段 ${esc(sw.phase)}</span><span class="chip">owner ${esc(sw.owner||'—')}</span>
  <span class="chip">Agents ${sw.agents||0}</span><span class="chip">WIP ${sw.wip||0}</span>
  <span class="chip">任务 ${sw.tasks_done||0}/${sw.tasks_total||0}</span></div>
  <h2>任务列表（${tasks.length}）</h2>
  <table><thead><tr><th>任务</th><th>状态</th><th>创建（派发）</th><th>领取</th><th>验收</th><th>租约剩余</th><th>年龄</th></tr></thead><tbody>
  ${tasks.map((t,i)=>`<tr class="click" onclick="showRow('projectTasks',${i})">
   <td>${esc(t.task_id)}<br><span class="muted">${esc(t.title)}</span></td>
   <td>${badge(t.status)}<br>${progressBar(t.progress)}<span class="muted">${esc(t.stage_label)} ${t.progress}%</span></td>
   <td>${esc(t.created_by_text)}</td><td>${esc(t.claimed_by_text)}</td><td>${esc(t.verified_by_text)}${t.independent_verify?' <span class="green">独立</span>':''}</td>
   <td>${fmtDur(t.lease_left_seconds)}</td><td>${fmtDur(t.age_seconds)}</td></tr>`).join('')||'<tr><td colspan="7" class="muted">无任务</td></tr>'}
  </tbody></table>
  <h2>蜂群列表（${agents.length}）</h2>
  <table><thead><tr><th>Agent</th><th>客户端</th><th>角色</th><th>状态</th><th>当前任务</th><th>租约剩余</th><th>last_seen</th></tr></thead><tbody>
  ${agents.map((a,i)=>`<tr class="click" onclick="showRow('projectAgents',${i})">
   <td>${esc(a.agent_id)}</td><td>${esc(a.client)}</td><td>${esc(a.role)}</td><td>${badge(a.activity)}</td>
   <td>${a.current_task?esc(a.current_task)+'<br><span class="muted">'+esc(a.task_title||'')+'</span>':'—'}</td>
   <td>${fmtDur(a.lease_left_seconds)}</td><td>${fmtTime(a.last_seen)}</td></tr>`).join('')||'<tr><td colspan="7" class="muted">无 Agent</td></tr>'}
  </tbody></table>`;
 if(!keep){box.scrollIntoView({behavior:'smooth',block:'start'});}
 }catch(e){$('#err').textContent='project: '+e.message;}}
function closeProject(){CURRENT_PROJECT=null;$('#project-detail').style.display='none';}
async function loadAgents(){try{const q=new URLSearchParams();
 const c=$('#agent-client').value.trim(), p=$('#agent-project').value.trim();
 if(c)q.set('client',c); if(p)q.set('project',p);
 const d=await api('/api/agents?'+q); CACHE.agents=d; $('#agents-body').innerHTML=d.map((a,i)=>
 `<tr class="click" onclick="showRow('agents',${i})">
 <td>${esc(a.agent_id)}</td><td>${projectCell(a.project_id)}</td><td>${esc(a.client)}</td><td>${esc(a.role)}</td><td>${esc(a.parent_agent)}</td>
 <td>${badge(a.activity)}<br><span class="muted">${esc(a.activity_basis||'')}</span></td><td>${a.current_task?esc(a.current_task)+'<br><span class="muted">'+esc(a.task_title||'')+'</span>':'—'}</td>
 <td>${fmtDur(a.elapsed_seconds)}</td><td>${fmtDur(a.lease_left_seconds)}</td><td>${fmtTime(a.last_seen)}</td></tr>`).join('');
}catch(e){$('#err').textContent='agents: '+e.message;}}
async function loadTasks(){try{const q=new URLSearchParams();
 for(const [k,id] of [['project','task-project'],['status','task-status'],['client','task-client'],['agent','task-agent']]){
  const v=$('#'+id).value.trim(); if(v)q.set(k,v); }
 const d=await api('/api/tasks?'+q); CACHE.tasks=d; $('#tasks-body').innerHTML=d.map((t,i)=>
 `<tr class="click" onclick="showRow('tasks',${i})">
 <td>${projectCell(t.project_id)}</td><td>${esc(t.task_id)}<br><span class="muted">${esc(t.title)}</span></td>
 <td>${badge(t.status)}<br>${progressBar(t.progress)}<span class="muted">${t.stage_label} ${t.progress}%</span></td>
 <td>${t.priority}/${esc(t.risk_level)}</td><td>${esc(t.created_by_text)}</td><td>${esc(t.claimed_by_text)}</td>
 <td>${esc(t.verified_by_text)}${t.independent_verify?' <span class="green">独立</span>':''}</td>
 <td>${fmtDur(t.lease_left_seconds)}</td><td>${fmtDur(t.age_seconds)}</td><td>${esc(t.parent_task_id)}</td></tr>`).join('');
}catch(e){$('#err').textContent='tasks: '+e.message;}}
async function loadTimeline(){try{const q=new URLSearchParams();
 for(const [k,id] of [['project','tl-project'],['client','tl-client'],['agent','tl-agent'],['task','tl-task']]){
  const v=$('#'+id).value.trim(); if(v)q.set(k,v); }
 const d=await api('/api/timeline?'+q);$('#timeline-body').innerHTML=d.map(e=>
 `<tr><td>${projectCell(e.project_id)}</td><td>${fmtTime(e.ts)}</td><td>${esc(e.type)}</td><td>${esc(e.client)}</td><td>${esc(e.agent_id)}</td>
  <td>${esc(e.task_id)}</td><td>${esc(e.summary)}</td></tr>`).join('');
}catch(e){$('#err').textContent='timeline: '+e.message;}}
async function loadEval(){try{const w=$('#eval-window').value; const d=await api('/api/eval?window='+encodeURIComponent(w));
 const hasScore = d.score!=null;
 $('#eval-score').textContent=hasScore?(d.score+' / 100'):'n/a';
 $('#eval-score').className='score '+(hasScore?(d.score>=85?'green':d.score>=60?'yellow':'red'):'muted');
 $('#eval-cats').innerHTML=Object.entries(d.categories).map(([k,v])=>
  `<div class="card"><div class="k">${k}</div><div class="v">${v==null?'—':v}</div></div>`).join('');
 $('#eval-gates').innerHTML=d.gates.map(g=>`<div class="gate"><b class="${g.status==='pass'?'green':g.status==='fail'?'red':'muted'}">${g.status==='na'?'N/A':(g.pass?'PASS':'FAIL')}</b>
  ${esc(g.name)} <span class="muted">${esc(g.key)}</span><pre>${esc(JSON.stringify(g.detail))}</pre></div>`).join('');
 $('#eval-metrics').textContent=JSON.stringify(d.metrics,null,2);
}catch(e){$('#err').textContent='eval: '+e.message;}}
function showRow(kind, idx){const arr=CACHE[kind]||[]; const obj=arr[idx]; if(obj) showJson(obj);}
function showJson(obj){let p=$('#detail'); if(!p){p=document.createElement('div');p.id='detail';
 p.style.cssText='position:fixed;right:16px;top:56px;bottom:16px;width:min(560px,92vw);z-index:20;overflow:auto';
 document.body.appendChild(p);} p.innerHTML='<pre>'+esc(JSON.stringify(obj,null,2))+'</pre>';}
async function refreshAll(){await Promise.all([loadProjects(),loadOverview(),loadSwarms(),loadAgents(),loadTasks(),loadTimeline(),loadEval()]);}
refreshAll(); setInterval(loadProjects, REFRESH*1000); setInterval(loadOverview, REFRESH*1000);
setInterval(loadAgents, REFRESH*1000);
</script></body></html>
"""


class MonitorHTTPHandler(BaseHTTPRequestHandler):
    server_version = "AgentSwarmMonitor/1.0"

    def log_message(self, fmt, *args):  # noqa: A003
        return

    def _send(self, body: bytes, status: int, content_type: str):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        for key, value in getattr(self, "_extra_headers", {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, payload, status=200):
        self._send(json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                   status, "application/json; charset=utf-8")

    def _html(self, text, status=200):
        self._send(text.encode("utf-8"), status, "text/html; charset=utf-8")

    def _authorize(self, q) -> bool:
        """M2: `Authorization: Bearer` first; `?token=` only as a logged fallback."""
        token = getattr(self.server, "token", None)  # type: ignore[attr-defined]
        if not token:
            return True
        auth = self.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            supplied = auth[7:].strip()
        elif q.get("token"):
            supplied = q.get("token")
            # Query tokens leak into browser history / proxy logs; keep them
            # working for one-off curl but tell the client to switch.
            self._extra_headers = {
                "X-Auth-Warning": "token-in-query; prefer Authorization: Bearer"}
        else:
            return False
        return hmac.compare_digest(str(supplied), str(token))

    def do_GET(self):  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        q = {k: v[-1] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        mon: Monitor = self.server.monitor  # type: ignore[attr-defined]
        self._extra_headers = {}
        if not self._authorize(q):
            self._json({"ok": False, "error": "unauthorized"}, 401)
            return

        def _limit(default, maximum=LIMIT_MAX):
            raw = q.get("limit")
            if raw in (None, ""):
                return default
            value = int(raw)
            if value < 1 or value > maximum:
                raise ValueError("limit must be 1..%d" % maximum)
            return value

        try:
            if parsed.path in ("/", "/index.html"):
                refresh = getattr(self.server, "refresh", 5)  # type: ignore[attr-defined]
                self._html(DASHBOARD_HTML.replace("__REFRESH__", str(refresh)))
            elif parsed.path == "/health":
                self._json({"ok": True, "service": "agent-swarm-monitor"})
            elif parsed.path == "/api/overview":
                # M4: cached aggregate (invalidated on every sync), one connection.
                self._json({"ok": True, "data": mon.overview(use_cache=True)})
            elif parsed.path == "/api/clients":
                self._json({"ok": True, "data": mon.clients()})
            elif parsed.path == "/api/swarms":
                self._json({"ok": True, "data": mon.swarms(q.get("include_archived") == "1")})
            elif parsed.path == "/api/agents":
                self._json({"ok": True, "data": mon.agents(
                    project=q.get("project") or None, client=q.get("client") or None,
                    include_stale=q.get("include_stale", "1") != "0")})
            elif parsed.path == "/api/tasks":
                self._json({"ok": True, "data": mon.tasks(
                    project=q.get("project") or None, status=q.get("status") or None,
                    client=q.get("client") or None, agent=q.get("agent") or None,
                    limit=_limit(500))})
            elif parsed.path == "/api/timeline":
                self._json({"ok": True, "data": mon.timeline(
                    project=q.get("project") or None, agent=q.get("agent") or None,
                    client=q.get("client") or None, task=q.get("task") or None,
                    etype=q.get("type") or None, limit=_limit(200))})
            elif parsed.path == "/api/eval":
                self._json({"ok": True, "data": mon.evaluate(
                    window=q.get("window") or "24h", project=q.get("project") or None,
                    use_cache=True)})
            elif parsed.path == "/api/verify":
                self._json({"ok": True, "data": mon.verify(
                    use_cache=True, deep=q.get("deep") == "1")})
            elif parsed.path == "/api/export":
                self._json({"ok": True, "data": {
                    "overview": mon.overview(use_cache=True), "agents": mon.agents(),
                    "tasks": mon.tasks(limit=2000), "timeline": mon.timeline(limit=1000),
                    "eval": mon.evaluate(window="24h", use_cache=True),
                    "verify": mon.verify(use_cache=True)}})
            else:
                self._json({"ok": False, "error": "not_found", "path": parsed.path}, 404)
        except ValueError as exc:  # bad request params
            self._json({"ok": False, "error": "bad_request", "message": str(exc)}, 400)
        except Exception as exc:  # noqa: BLE001
            self._json({"ok": False, "error": "internal_error"}, 500)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _print_table(rows: list[dict], columns: list[str]):
    if not rows:
        print("(empty)")
        return
    widths = {}
    for c in columns:
        widths[c] = max(len(str(c)), max(len(str(r.get(c, ""))) for r in rows))
    print("  ".join(str(c).ljust(widths[c]) for c in columns))
    print("  ".join("-" * widths[c] for c in columns))
    for r in rows:
        print("  ".join(str(r.get(c, "")).ljust(widths[c]) for c in columns))


def build_monitor(args) -> Monitor:
    home = monitor_home(args)
    db = None
    if getattr(args, "db", None):
        db = pathlib.Path(args.db).expanduser().resolve()
    mon = Monitor(home, db)
    return mon


def check_bind_policy(bind: str, token: str | None,
                      allow_insecure: bool = False) -> tuple:
    """M2: decide whether ``serve --bind`` is allowed.

    Returns ``(ok, warnings, error)``. Loopback stays allowed without a token;
    a LAN bind requires ``--token`` unless the operator explicitly opts into
    ``--allow-insecure`` (which only warns). This is a guard rail, not a
    cryptographic control: see reference/monitor.md for the full boundary.
    """
    bind = str(bind or "").strip()
    token = (token or "").strip() or None
    loopback = bind in LOOPBACK_BINDS or bind.startswith("127.")
    if loopback or token:
        return True, [], None
    warning = ("WARNING: --bind %s without --token exposes swarm activity to the "
               "LAN; anyone who can reach this port can read tasks/agents/events."
               % bind)
    if allow_insecure:
        return True, [warning], None
    return False, [], (
        "refusing to bind %s without --token; pass --token <secret>, keep the "
        "default 127.0.0.1, or add --allow-insecure if you really mean it" % bind)


def _emit(args, command: str, data):
    if getattr(args, "json", False):
        print(json.dumps({"ok": True, "command": command, "data": data}, ensure_ascii=False))
    return data


def cmd_init(args) -> int:
    mon = build_monitor(args)
    mon.init()
    _emit(args, "monitor.init", {"home": str(mon.home), "db": str(mon.db_path)})
    if not args.json:
        print("initialized %s" % mon.db_path)
    return 0


def cmd_sync(args) -> int:
    mon = build_monitor(args)
    result = mon.sync(rebuild=args.rebuild, quiet=True)
    _emit(args, "monitor.sync", result)
    if not args.json:
        print("synced %(counts)s in %(elapsed_seconds)ss -> %(db)s" % result)
    return 0


def cmd_rebuild(args) -> int:
    args.rebuild = True
    return cmd_sync(args)


def cmd_verify(args) -> int:
    mon = build_monitor(args)
    result = mon.verify()
    print(json.dumps({"ok": result["ok"], "command": "monitor.verify", "data": result},
                     ensure_ascii=False))
    return 0 if result["ok"] else 2


def cmd_watch(args) -> int:
    mon = build_monitor(args)
    mon.sync(rebuild=False, quiet=True)
    print("watching %s every %ss (Ctrl-C to stop)" % (mon.home, args.interval), flush=True)
    try:
        while True:
            time.sleep(max(1, int(args.interval)))
            try:
                mon.sync(quiet=True)
                print(json.dumps({"ts": now_iso(), "ok": True, "event": "sync"}), flush=True)
            except Exception as exc:  # noqa: BLE001
                print(json.dumps({"ts": now_iso(), "ok": False, "error": str(exc)}), flush=True)
    except KeyboardInterrupt:
        print("stopped", flush=True)
    return 0


def cmd_serve(args) -> int:
    ok, warnings, error = check_bind_policy(
        args.bind, args.token, allow_insecure=getattr(args, "allow_insecure", False))
    for warning in warnings:
        print(warning, file=sys.stderr, flush=True)
    if not ok:
        print(json.dumps({"ok": False, "command": "monitor.serve",
                          "error": {"code": "INSECURE_BIND", "message": error}},
                         ensure_ascii=False))
        return 2
    mon = build_monitor(args)
    if not args.no_sync:
        mon.sync(quiet=True)
    server = ThreadingHTTPServer((args.bind, int(args.port)), MonitorHTTPHandler)
    server.monitor = mon  # type: ignore[attr-defined]
    server.refresh = int(args.refresh)  # type: ignore[attr-defined]
    server.token = args.token  # type: ignore[attr-defined]
    if args.watch:
        interval = max(2, int(args.interval))

        def loop():
            while True:
                time.sleep(interval)
                try:
                    mon.sync(quiet=True)
                except Exception:
                    pass

        threading.Thread(target=loop, daemon=True).start()
    url = "http://%s:%s/" % (args.bind, args.port)
    print("Agent-Swarm Monitor: %s" % url, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("stopped", flush=True)
    finally:
        server.server_close()
    return 0


def cmd_eval(args) -> int:
    mon = build_monitor(args)
    result = mon.evaluate(window=args.window, project=args.project,
                          include_archived=args.include_archived,
                          persist=args.persist)
    _emit(args, "monitor.eval", result)
    if not args.json:
        score = "n/a" if result["score"] is None else result["score"]
        print("score=%s functional_pass=%s" % (score, result["functional_pass"]))
        for g in result["gates"]:
            print("  %-4s %s %s" % (g["status"].upper(), g["key"], g["name"]))
        print("  categories:", json.dumps(result["categories"], ensure_ascii=False))
        print("  metrics:", json.dumps({k: v for k, v in result["metrics"].items()
                                        if k not in ("deadlines",)}, ensure_ascii=False))
    return 0


def cmd_clients(args) -> int:
    mon = build_monitor(args)
    rows = mon.clients()
    _emit(args, "monitor.clients", rows)
    if not args.json:
        _print_table(rows, ["client", "active_agents", "agents", "capacity",
                            "slots_free", "last_seen"])
    return 0


def cmd_swarms(args) -> int:
    mon = build_monitor(args)
    rows = mon.swarms(include_archived=args.include_archived)
    _emit(args, "monitor.swarms", rows)
    if not args.json:
        for r in rows:
            r["clients"] = ",".join(r["clients"])
            r["planner"] = r.get("planner_client") or "—"
        _print_table(rows, ["project_id", "name", "status", "phase", "planner",
                            "election_phase", "clients", "agents",
                            "wip", "tasks_done", "tasks_total", "progress"])
    return 0


def cmd_agents(args) -> int:
    mon = build_monitor(args)
    rows = mon.agents(project=args.project, client=args.client)
    _emit(args, "monitor.agents", rows)
    if not args.json:
        for r in rows:
            r["lease"] = ("%ss" % r["lease_left_seconds"]) if r["lease_left_seconds"] is not None else "—"
            r["elapsed"] = ("%ss" % r["elapsed_seconds"]) if r["elapsed_seconds"] is not None else "—"
        _print_table(rows, ["agent_id", "project_id", "client", "role", "activity", "activity_basis", "current_task",
                            "task_status", "elapsed", "lease"])
    return 0


def cmd_tasks(args) -> int:
    mon = build_monitor(args)
    rows = mon.tasks(project=args.project, status=args.status, client=args.client,
                     agent=args.agent, limit=args.limit)
    _emit(args, "monitor.tasks", rows)
    if not args.json:
        for r in rows:
            r["creator"] = r["created_by_text"]
            r["claimer"] = r["claimed_by_text"]
            r["verifier"] = r["verified_by_text"]
        _print_table(rows, ["project_id", "task_id", "status", "priority", "creator", "claimer",
                            "verifier", "progress", "lease_left_seconds"])
    return 0


def _local_ts(value):
    """Render a stored UTC timestamp (``...Z``) in the local timezone for humans.

    JSON output stays UTC (the schema contract); only human-facing CLI tables
    convert, so a 22:11 Beijing event is not shown as 14:11.
    """
    if not value:
        return value
    try:
        dt = _dt.datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return value
    local = dt.replace(tzinfo=_dt.timezone.utc).astimezone()
    return local.strftime("%Y-%m-%d %H:%M:%S %z")


def cmd_timeline(args) -> int:
    mon = build_monitor(args)
    rows = mon.timeline(project=args.project, agent=args.agent, client=args.client,
                        task=args.task, etype=args.type, limit=args.limit)
    _emit(args, "monitor.timeline", rows)
    if not args.json:
        for row in rows:
            row["ts"] = _local_ts(row.get("ts"))
        _print_table(rows, ["project_id", "ts", "type", "client", "agent_id", "task_id", "summary"])
    return 0


def cmd_query(args) -> int:
    mon = build_monitor(args)
    sql = args.sql.strip()
    if not re.match(r"(?is)^(select|with|pragma)\b", sql):
        print(json.dumps({"ok": False, "error": {"code": "READ_ONLY",
                          "message": "only SELECT/WITH/PRAGMA allowed"}}, ensure_ascii=False))
        return 2
    if re.match(r"(?is)^pragma\b", sql) and not re.match(
            r"(?is)^pragma\s+(table_info|index_list|index_info|foreign_key_list|"
            r"database_list|compile_options|user_version)\b", sql):
        print(json.dumps({"ok": False, "error": {"code": "READ_ONLY",
                          "message": "only read-only PRAGMAs are allowed"}}, ensure_ascii=False))
        return 2
    conn = mon.connect(readonly=True)
    try:
        conn.execute("PRAGMA query_only=1")
        cur = conn.execute(sql)
        rows = [dict(r) for r in cur.fetchmany(int(args.limit))]
        _emit(args, "monitor.query", {"rows": rows, "count": len(rows)})
        if not args.json:
            _print_table(rows, list(rows[0].keys()) if rows else [])
    except sqlite3.Error as exc:
        print(json.dumps({"ok": False, "error": {"code": "SQL_ERROR", "message": str(exc)}},
                         ensure_ascii=False))
        return 2
    finally:
        conn.close()
    return 0


def cmd_snapshot(args) -> int:
    import html as _html
    mon = build_monitor(args)
    data = {"overview": mon.overview(), "agents": mon.agents(), "tasks": mon.tasks(limit=500),
            "eval": mon.evaluate(window="24h")}
    out = pathlib.Path(args.out).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    parts = ["<!doctype html><meta charset='utf-8'><title>Agent-Swarm snapshot</title>",
             "<style>body{background:#0e1117;color:#e6edf3;font:13px system-ui;padding:16px}"
             "table{border-collapse:collapse;width:100%;margin:8px 0 20px}"
             "th,td{border:1px solid #30363d;padding:4px 6px;text-align:left}"
             "th{background:#1c2128}.muted{color:#8b949e}</style>",
             "<h1>Agent-Swarm snapshot</h1><p class='muted'>%s</p>" % now_iso()]
    ov = data["overview"]
    health = ov["kpi"]["health_score"]
    parts.append("<p>clients=%s swarms=%s agents=%s wip=%s score=%s</p>" % (
        ov["kpi"]["clients_active"], ov["kpi"]["swarms_total"], ov["kpi"]["agents_total"],
        ov["kpi"]["wip"], "n/a" if health is None else health))
    parts.append("<h2>Agents</h2><table><tr><th>Agent</th><th>client</th><th>role</th>"
                 "<th>activity</th><th>task</th><th>last_seen</th></tr>")
    for a in data["agents"]:
        parts.append("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % tuple(
            _html.escape(str(x)) for x in (a["agent_id"], a["client"], a["role"],
                                           a["activity"], a["current_task"] or "", a["last_seen"] or "")))
    parts.append("</table><h2>Tasks</h2><table><tr><th>Task</th><th>status</th><th>creator</th>"
                 "<th>claimer</th><th>verifier</th><th>progress</th></tr>")
    for t in data["tasks"]:
        parts.append("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % tuple(
            _html.escape(str(x)) for x in (t["task_id"], t["status"], t["created_by_text"],
                                           t["claimed_by_text"], t["verified_by_text"], t["progress"])))
    parts.append("</table><h2>Eval</h2><pre>%s</pre>" % _html.escape(
        json.dumps(data["eval"], ensure_ascii=False, indent=2)))
    out.write_text("\n".join(parts), encoding="utf-8")
    print(json.dumps({"ok": True, "command": "monitor.snapshot", "data": {"out": str(out)}},
                     ensure_ascii=False))
    return 0


def cmd_bench(args) -> int:
    """W-P2-6: synthetic-load benchmark for sync / overview / eval latency.

    Builds a throw-away home with N events, a few tasks/deliveries/agents, then
    measures ingest + hot-path query latency. Run with ``--events 100000`` to
    fill the plan's acceptance numbers; the default is small enough for CI smoke.
    """
    import shutil as _shutil
    import tempfile as _tempfile

    total = int(args.events)
    tmp = pathlib.Path(_tempfile.mkdtemp(prefix="swarm-monitor-bench-"))
    try:
        home = tmp / "home"
        pdir = home / "projects" / "P-bench-000001"
        for rel in ("board/tasks", "board/events", "agents", "delivery"):
            (pdir / rel).mkdir(parents=True, exist_ok=True)
        now = _dt.datetime.now(_dt.timezone.utc)

        def iso(offset):
            return (now + _dt.timedelta(seconds=offset)).strftime("%Y-%m-%dT%H:%M:%SZ")

        clients = ["dsh", "zcode", "qwen", "other"]
        (pdir / "PROJECT.json").write_text(json.dumps({
            "project_id": "P-bench-000001", "name": "bench swarm", "status": "active",
            "phase": "implementation", "created_at": iso(-7200),
            "created_by": "A-bench-0", "updated_at": iso(-10), "version": 1,
            "goal_key": "0123456789abcdef", "goal": {"statement": "bench"},
            "policy": {},
        }, ensure_ascii=False), encoding="utf-8")
        for index in range(4):
            agent_id = "A-bench-%d" % index
            (pdir / "agents" / (agent_id + ".json")).write_text(json.dumps({
                "agent_id": agent_id, "client": clients[index], "status": "active",
                "capabilities": ["implementation"], "max_concurrency": 1,
                "current_tasks": [], "joined_at": iso(-3600 + index * 60),
                "last_seen": iso(-10 - index), "version": 1,
                "metadata": {"role": "coordinator" if index == 0 else "worker",
                             "parent_agent": None if index == 0 else "A-bench-0",
                             "client_slot": index or None},
            }, ensure_ascii=False), encoding="utf-8")
        task_docs = []
        for index in range(20):
            task_id = "T-%03d" % (index + 1)
            task = {"task_id": task_id, "project_id": "P-bench-000001",
                    "parent_task_id": None, "title": "bench task %d" % index,
                    "type": "implementation", "status": "ready", "objective": "bench",
                    "inputs": [], "outputs": [], "dependencies": [],
                    "acceptance_criteria": [], "required_capabilities": [],
                    "estimated_cost": 1, "priority": 50, "risk_level": "low",
                    "claim": None, "result": None, "created_by": "A-bench-0",
                    "created_at": iso(-3600), "updated_at": iso(-60), "version": 1}
            task_docs.append(task)
            (pdir / "board" / "tasks" / (task_id + ".json")).write_text(
                json.dumps(task, ensure_ascii=False), encoding="utf-8")
        for index in range(10):
            delivery_id = "DL-%03d" % (index + 1)
            (pdir / "delivery" / (delivery_id + ".json")).write_text(json.dumps({
                "delivery_id": delivery_id, "project_id": "P-bench-000001",
                "task_id": "T-%03d" % (index + 1), "agent_id": "A-bench-1",
                "status": "verified", "summary": "bench",
                "artifacts": [], "tests": [], "acceptance": [],
                "known_limits": [], "follow_ups": [], "checks": {},
                "submitted_at": iso(-600), "verified_at": iso(-500),
                "verified_by": "A-bench-0", "version": 1,
            }, ensure_ascii=False), encoding="utf-8")
        event_types = ["task.created", "task.claimed", "task.progress",
                       "task.completed", "agent.heartbeat", "delivery.submitted",
                       "delivery.verified"]
        lines = []
        for index in range(total):
            lines.append(json.dumps({
                "event_id": "E-bench-%08d" % index,
                "type": event_types[index % len(event_types)],
                "ts": iso(-3600 + (index % 1800)),
                "agent_id": "A-bench-%d" % (index % 4),
                "client": clients[index % 4],
                "project_id": "P-bench-000001",
                "task_id": "T-%03d" % (index % 20 + 1),
                "summary": "bench event %d" % index,
                "details": {},
            }, ensure_ascii=False))
        event_path = pdir / "board" / "events" / (now.strftime("%Y-%m-%d") + ".jsonl")
        event_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        mon = Monitor(home, tmp / "bench.db")
        mon.init()
        started = time.perf_counter()
        sync_result = mon.sync(quiet=True)
        sync_ms = round((time.perf_counter() - started) * 1000.0, 1)
        started = time.perf_counter()
        mon.overview()
        overview_ms = round((time.perf_counter() - started) * 1000.0, 1)
        mon.overview(use_cache=True)  # warm the response cache
        started = time.perf_counter()
        mon.overview(use_cache=True)
        overview_cached_ms = round((time.perf_counter() - started) * 1000.0, 1)
        started = time.perf_counter()
        eval_result = mon.evaluate(window="24h")
        eval_ms = round((time.perf_counter() - started) * 1000.0, 1)
        started = time.perf_counter()
        mon.verify(deep=False)
        verify_ms = round((time.perf_counter() - started) * 1000.0, 1)
        started = time.perf_counter()
        mon.verify(deep=True)
        verify_deep_ms = round((time.perf_counter() - started) * 1000.0, 1)
        try:
            db_bytes = (tmp / "bench.db").stat().st_size
        except OSError:
            db_bytes = None
        data = {"events": total, "sync_ms": sync_ms, "overview_ms": overview_ms,
                "overview_cached_ms": overview_cached_ms, "eval_ms": eval_ms,
                "verify_ms": verify_ms, "verify_deep_ms": verify_deep_ms,
                "db_bytes": db_bytes,
                "counts": sync_result["counts"], "score": eval_result["score"]}
        _emit(args, "monitor.bench", data)
        if not args.json:
            print("events=%s sync=%sms overview=%sms cached=%sms eval=%sms "
                  "verify=%sms verify_deep=%sms db=%s"
                  % (total, sync_ms, overview_ms, overview_cached_ms, eval_ms,
                     verify_ms, verify_deep_ms, db_bytes))
        return 0
    finally:
        _shutil.rmtree(str(tmp), ignore_errors=True)


def _bounded_int(minimum: int, maximum: int, label: str):
    def parse(raw):
        try:
            value = int(raw)
        except (TypeError, ValueError):
            raise argparse.ArgumentTypeError("%s must be an integer" % label)
        if value < minimum or value > maximum:
            raise argparse.ArgumentTypeError(
                "%s must be in %d..%d (got %s)" % (label, minimum, maximum, raw))
        return value
    return parse


def _add_common(p):
    p.add_argument("--home", help="swarm home (default: resolved ~/.agent-swarm)")
    p.add_argument("--db", help="monitor SQLite path (default: <home>/monitor/swarm.db)")
    p.add_argument("--json", action="store_true", help="machine-readable output")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Agent-Swarm read-only monitor / dashboard / eval")
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("init", help="create monitor DB")
    _add_common(sp); sp.set_defaults(func=cmd_init)

    sp = sub.add_parser("sync", help="incremental ingest")
    _add_common(sp); sp.add_argument("--rebuild", action="store_true")
    sp.set_defaults(func=cmd_sync)

    sp = sub.add_parser("rebuild", help="drop and re-ingest")
    _add_common(sp); sp.set_defaults(func=cmd_rebuild)

    sp = sub.add_parser("verify", help="DB vs files consistency")
    _add_common(sp); sp.set_defaults(func=cmd_verify)

    sp = sub.add_parser("watch", help="poll and sync")
    _add_common(sp); sp.add_argument(
        "--interval", type=_bounded_int(1, 86400, "interval"), default=10)
    sp.set_defaults(func=cmd_watch)

    sp = sub.add_parser("serve", help="start dashboard")
    _add_common(sp); sp.add_argument("--bind", default="127.0.0.1")
    sp.add_argument("--port", type=_bounded_int(1, 65535, "port"), default=19333)
    sp.add_argument("--refresh", type=_bounded_int(1, 3600, "refresh"), default=5)
    sp.add_argument("--interval", type=_bounded_int(1, 86400, "interval"), default=10)
    sp.add_argument("--watch", action="store_true")
    sp.add_argument("--no-sync", action="store_true")
    sp.add_argument("--token", help="bearer token required by every HTTP request")
    sp.add_argument("--allow-insecure", action="store_true",
                    help="allow a non-loopback --bind without --token (warns only)")
    sp.set_defaults(func=cmd_serve)

    sp = sub.add_parser("eval", help="skill scorecard")
    _add_common(sp); sp.add_argument("--window", default="24h")
    sp.add_argument("--project"); sp.add_argument("--include-archived", action="store_true")
    sp.add_argument("--persist", action="store_true")
    sp.set_defaults(func=cmd_eval)

    sp = sub.add_parser("clients", help="client roster")
    _add_common(sp); sp.set_defaults(func=cmd_clients)

    sp = sub.add_parser("swarms", help="projects/swarms")
    _add_common(sp); sp.add_argument("--include-archived", action="store_true")
    sp.set_defaults(func=cmd_swarms)

    sp = sub.add_parser("agents", help="agent activity")
    _add_common(sp); sp.add_argument("--project"); sp.add_argument("--client")
    sp.set_defaults(func=cmd_agents)

    sp = sub.add_parser("tasks", help="task pool")
    _add_common(sp); sp.add_argument("--project"); sp.add_argument("--status")
    sp.add_argument("--client"); sp.add_argument("--agent")
    sp.add_argument("--limit", type=_bounded_int(1, LIMIT_MAX, "limit"), default=500)
    sp.set_defaults(func=cmd_tasks)

    sp = sub.add_parser("timeline", help="event timeline")
    _add_common(sp); sp.add_argument("--project"); sp.add_argument("--client")
    sp.add_argument("--agent"); sp.add_argument("--task"); sp.add_argument("--type")
    sp.add_argument("--limit", type=_bounded_int(1, LIMIT_MAX, "limit"), default=200)
    sp.set_defaults(func=cmd_timeline)

    sp = sub.add_parser("query", help="read-only SQL")
    _add_common(sp); sp.add_argument("sql")
    sp.add_argument("--limit", type=_bounded_int(1, LIMIT_MAX, "limit"), default=500)
    sp.set_defaults(func=cmd_query)

    sp = sub.add_parser("bench", help="synthetic sync/overview latency benchmark")
    _add_common(sp); sp.add_argument(
        "--events", type=_bounded_int(1, 2000000, "events"), default=100000)
    sp.set_defaults(func=cmd_bench)

    sp = sub.add_parser("snapshot", help="static HTML summary")
    _add_common(sp); sp.add_argument("--out", required=True)
    sp.set_defaults(func=cmd_snapshot)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": {"code": "MONITOR_ERROR",
                          "message": "%s: %s" % (type(exc).__name__, exc)}},
                         ensure_ascii=False))
        return 2


if __name__ == "__main__":
    sys.exit(main())


