"""Regression tests for the core-library review fixes (SW-1, SW-2, F-01, F-02).

Derived from the 2026-11-02 review reports:

* SW-1 — ``swarmlib.write_json_versioned`` must be an *atomic* CAS (per-file
  lock: two processes can no longer read version=N and both write N+1), so
  concurrent ``update_agent``/``update_agent_tasks`` calls (heartbeat vs claim)
  no longer lose ``current_tasks`` entries.
* SW-2 — project/agent/task ids are validated at every path boundary; ``..``,
  ``C:/evil`` and ``A-../x`` raise ``SEMANTIC_INVALID`` (exit 2) instead of
  escaping the swarm home.
* F-01 — non-ASCII names no longer collapse to one slug, and ``create`` only
  reuses a project on an exact name/goal identity (never on fuzzy similarity).
* F-02 — goal normalization unifies path separators *before* stripping the
  invocation wrapper, so ``\\agent-swarm: X`` and ``agent-swarm: X`` share one
  ``goal_key``.

Run from the skill root::

    python -m unittest discover -s tests -p "test_review_core.py" -v
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

try:
    import helpers
except ImportError:  # pragma: no cover - direct execution from tests/
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import helpers

sys.path.insert(0, str(helpers.SCRIPTS_DIR))

try:
    import swarmlib as lib  # noqa: E402
except Exception:  # pragma: no cover - engine missing
    lib = None


def _require_lib(testcase):
    """Skip (do not error) when scripts/swarmlib.py is missing entirely."""
    if lib is None:
        testcase.skipTest("blocked: scripts/swarmlib.py missing")


class ReviewCoreCase(unittest.TestCase):
    """One throw-away directory per test; shared swarmlib import."""

    @classmethod
    def setUpClass(cls):
        cls.lib = helpers.require_swarmlib()
        _require_lib(cls)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agent-swarm-review-"))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def run_python(self, source, timeout=180):
        """Write *source* to a temp script and run it with the test interpreter."""
        script = self.tmp / ("worker-%d.py" % len(list(self.tmp.glob("worker-*.py"))))
        script.write_text(textwrap.dedent(source), encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, str(script)],
            cwd=str(self.tmp),
            env=helpers.subprocess_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
        )
        return proc.returncode, proc.stdout.decode("utf-8", "replace"), \
            proc.stderr.decode("utf-8", "replace")


# ======================================================================================
# SW-1: versioned CAS is atomic under a per-file lock; concurrent updates are serialized
# ======================================================================================

class VersionedCasTests(ReviewCoreCase):
    def _seed_agent(self, pdir=None):
        pdir = pdir or (self.tmp / "projects" / "P-test-abcdef")
        agents = pdir / "agents"
        agents.mkdir(parents=True, exist_ok=True)
        path = agents / "A-test-01.json"
        self.lib.write_json(path, {
            "agent_id": "A-test-01",
            "client": "other",
            "status": "active",
            "capabilities": [],
            "max_concurrency": 1,
            "current_tasks": [],
            "joined_at": self.lib.ts_str(),
            "last_seen": self.lib.ts_str(),
            "metadata": {"role": "coordinator"},
            "version": 1,
        })
        return pdir, path

    def test_versioned_write_blocks_while_path_lock_is_held(self):
        """SW-1: the CAS read-compare-write runs under a cross-process file lock."""
        _pdir, path = self._seed_agent()
        script = """
            import json, sys
            sys.path.insert(0, %r)
            import swarmlib as lib
            path = %r
            doc = lib.read_json(path)
            doc["marker"] = "writer"
            written = lib.write_json_versioned(path, doc, 1)
            print(json.dumps({"version": written["version"]}))
        """ % (str(helpers.SCRIPTS_DIR), str(path))
        script_path = self.tmp / "cas-writer.py"
        script_path.write_text(textwrap.dedent(script), encoding="utf-8")
        proc = subprocess.Popen(
            [sys.executable, str(script_path)],
            cwd=str(self.tmp),
            env=helpers.subprocess_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            with self.lib._version_lock(path):
                time.sleep(0.6)
                self.assertIsNone(
                    proc.poll(),
                    msg="SW-1: a versioned write must wait while another process "
                        "holds the target file's version lock")
        finally:
            try:
                stdout, stderr = proc.communicate(timeout=120)
            except subprocess.TimeoutExpired:  # pragma: no cover - defensive
                proc.kill()
                stdout, stderr = proc.communicate()
                self.fail("SW-1: the blocked writer never finished after the lock was released")
        self.assertEqual(proc.returncode, 0,
                         msg="writer failed:\n%s" % stderr.decode("utf-8", "replace"))
        result = json.loads(stdout.decode("utf-8", "replace").strip())
        self.assertEqual(result["version"], 2)
        final = self.lib.read_json(path)
        self.assertEqual(final.get("marker"), "writer")
        self.assertEqual(final.get("version"), 2)

    def _cas_worker(self, name, ready_dir, path):
        return """
            import json, os, sys, time
            sys.path.insert(0, %r)
            import swarmlib as lib
            path = %r
            marker = %r
            ready_dir = %r
            with open(os.path.join(ready_dir, %r), "w", encoding="utf-8") as fh:
                fh.write("ready")
            deadline = time.time() + 10
            while time.time() < deadline:
                if len([n for n in os.listdir(ready_dir) if n.endswith(".ready")]) >= 2:
                    break
                time.sleep(0.01)
            doc = lib.read_json(path)
            doc["marker"] = marker
            try:
                written = lib.write_json_versioned(path, doc, 1)
            except lib.SwarmError as exc:
                print(json.dumps({"ok": False, "marker": marker,
                                  "code": exc.code, "exit_code": exc.exit_code}))
            else:
                print(json.dumps({"ok": True, "marker": marker,
                                  "version": written["version"]}))
        """ % (str(helpers.SCRIPTS_DIR), str(path),
               name, str(ready_dir), name + ".ready")

    def test_concurrent_cas_has_exactly_one_winner(self):
        """SW-1: two writers that both expect version=1 cannot both write version=2."""
        _pdir, path = self._seed_agent()
        ready_dir = self.tmp / "ready"
        ready_dir.mkdir()
        procs = []
        for name in ("alpha", "beta"):
            script_path = self.tmp / ("cas-%s.py" % name)
            script_path.write_text(
                textwrap.dedent(self._cas_worker(name, ready_dir, path)),
                encoding="utf-8")
            procs.append(subprocess.Popen(
                [sys.executable, str(script_path)],
                cwd=str(self.tmp),
                env=helpers.subprocess_env(),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            ))
        results = []
        for proc in procs:
            stdout, stderr = proc.communicate(timeout=180)
            self.assertEqual(proc.returncode, 0,
                             msg="CAS worker failed:\n%s"
                                 % stderr.decode("utf-8", "replace"))
            results.append(json.loads(stdout.decode("utf-8", "replace").strip()))
        winners = [row for row in results if row["ok"]]
        losers = [row for row in results if not row["ok"]]
        self.assertEqual(len(winners), 1,
                         msg="SW-1: exactly one CAS writer may win, got %r" % (results,))
        self.assertEqual(len(losers), 1,
                         msg="SW-1: the losing CAS writer must report a conflict, got %r"
                             % (results,))
        self.assertEqual(losers[0]["code"], "VERSION_CONFLICT")
        self.assertEqual(losers[0]["exit_code"], self.lib.EXIT_CONFLICT)
        final = self.lib.read_json(path)
        self.assertEqual(final.get("version"), 2)
        self.assertEqual(final.get("marker"), winners[0]["marker"],
                         msg="SW-1: the file must hold the winner's payload, got %r" % (final,))

    def test_concurrent_update_agent_tasks_loses_no_entry(self):
        """SW-1 repro: heartbeat + claim interleaving must not drop current_tasks."""
        pdir, path = self._seed_agent()
        worker = """
            import json, os, sys, time
            sys.path.insert(0, %r)
            import swarmlib as lib
            pdir = %r
            prefix = %r
            ready_dir = %r
            with open(os.path.join(ready_dir, %r), "w", encoding="utf-8") as fh:
                fh.write("ready")
            deadline = time.time() + 10
            while time.time() < deadline:
                if len([n for n in os.listdir(ready_dir) if n.endswith(".ready")]) >= 2:
                    break
                time.sleep(0.01)
            try:
                for index in range(5):
                    lib.update_agent_tasks(pdir, "A-test-01",
                                           add="%%s-%%02d" %% (prefix, index))
                    time.sleep(0.005)
            except Exception as exc:
                print(json.dumps({"ok": False, "error": repr(exc)}))
            else:
                print(json.dumps({"ok": True}))
        """
        ready_dir = self.tmp / "ready"
        ready_dir.mkdir()
        procs = []
        for name in ("task", "heart"):
            script_path = self.tmp / ("tasks-%s.py" % name)
            script_path.write_text(textwrap.dedent(worker % (
                str(helpers.SCRIPTS_DIR), str(pdir), name, str(ready_dir),
                name + ".ready")), encoding="utf-8")
            procs.append(subprocess.Popen(
                [sys.executable, str(script_path)],
                cwd=str(self.tmp),
                env=helpers.subprocess_env(),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            ))
        for proc in procs:
            stdout, stderr = proc.communicate(timeout=180)
            self.assertEqual(proc.returncode, 0,
                             msg="update worker failed:\n%s"
                                 % stderr.decode("utf-8", "replace"))
            payload = json.loads(stdout.decode("utf-8", "replace").strip())
            self.assertIs(payload.get("ok"), True,
                          msg="SW-1: concurrent update_agent_tasks failed: %r" % (payload,))
        final = self.lib.read_json(path)
        expected = {"task-%02d" % i for i in range(5)} | {"heart-%02d" % i for i in range(5)}
        self.assertEqual(set(final.get("current_tasks") or []), expected,
                         msg="SW-1: a current_tasks update was lost: %r"
                             % (final.get("current_tasks"),))
        self.assertEqual(final.get("version"), 11,
                         msg="SW-1: 10 serialized patches after version 1 must reach 11, got %r"
                             % (final.get("version"),))


# ======================================================================================
# SW-2: ids are validated at path boundaries (no traversal out of the swarm home)
# ======================================================================================

class PathBoundaryTests(ReviewCoreCase):
    BAD_PROJECT_IDS = (
        "../x", "..", "C:/evil", "/evil", "C:\\evil",
        "P-test-abcdef/../../x", "P-test-abcdef/", "",
    )
    BAD_AGENT_IDS = ("A-../x", "../../x", "A-a/../b", "", "A-test-01/x")

    def assert_semantic_invalid(self, callable_, *args):
        with self.assertRaises(self.lib.SwarmError) as caught:
            callable_(*args)
        error = caught.exception
        self.assertEqual(error.code, "SEMANTIC_INVALID",
                         msg="SW-2: expected SEMANTIC_INVALID, got %r" % (error.code,))
        self.assertEqual(error.exit_code, self.lib.EXIT_USAGE,
                         msg="SW-2: invalid ids are a usage error (exit 2)")

    def test_project_dir_rejects_traversal_and_absolute_ids(self):
        for bad in self.BAD_PROJECT_IDS:
            with self.subTest(project_id=bad):
                self.assert_semantic_invalid(self.lib.project_dir, self.tmp, bad)

    def test_load_project_rejects_traversal(self):
        for bad in ("../x", "C:/evil"):
            with self.subTest(project_id=bad):
                self.assert_semantic_invalid(self.lib.load_project, self.tmp, bad)

    def test_agent_path_and_read_agent_reject_traversal(self):
        pdir = self.lib.project_dir(self.tmp, "P-test-abcdef")
        for bad in self.BAD_AGENT_IDS:
            with self.subTest(agent_id=bad):
                self.assert_semantic_invalid(self.lib.agent_path, pdir, bad)
                self.assert_semantic_invalid(self.lib.read_agent, pdir, bad)

    def test_task_claim_approval_paths_reject_traversal(self):
        pdir = self.lib.project_dir(self.tmp, "P-test-abcdef")
        for bad in ("T-001/../../x", "../x", "T-abc", "", "T-001.txt"):
            with self.subTest(task_id=bad):
                self.assert_semantic_invalid(self.lib.task_path, pdir, bad)
                self.assert_semantic_invalid(self.lib.claim_path, pdir, bad)
                self.assert_semantic_invalid(self.lib.read_task, pdir, bad)
                self.assert_semantic_invalid(self.lib.approval_path, pdir, bad)

    def test_valid_ids_still_resolve_to_the_contract_paths(self):
        pdir = self.lib.project_dir(self.tmp, "P-test-abcdef")
        self.assertEqual(pdir, self.tmp / "projects" / "P-test-abcdef")
        self.assertEqual(self.lib.task_path(pdir, "T-001"),
                         pdir / "board" / "tasks" / "T-001.json")
        self.assertEqual(self.lib.claim_path(pdir, "T-101"),
                         pdir / "board" / "claims" / "T-101.json")
        self.assertEqual(self.lib.approval_path(pdir, "T-007"),
                         pdir / "approvals" / "T-007.json")
        self.assertEqual(self.lib.agent_path(pdir, "A-test-01"),
                         pdir / "agents" / "A-test-01.json")
        # legacy 6-hex, widened 16-hex and deterministic P-goal-<12hex> ids stay valid
        for project_id in ("P-agent-swarm-3f9a2c",
                           "P-agent-swarm-0123456789abcdef",
                           "P-goal-0123456789ab"):
            with self.subTest(project_id=project_id):
                self.assertEqual(self.lib.project_dir(self.tmp, project_id).name,
                                 project_id)


class PathBoundaryCLITests(helpers.SwarmTestCase):
    def setUp(self):
        super().setUp()
        self.init_home()

    def init_home(self):
        return self.assert_ok(
            self.cli("init_swarm.py", "init", project=False), "init_swarm")

    def test_cli_rejects_traversing_project_flag(self):
        for bad in ("../x", "C:/evil"):
            with self.subTest(project=bad):
                result = self.cli("swarm.py", "status", project=bad)
                body = self.assert_failure(
                    result, code="SEMANTIC_INVALID", exit_code=helpers.EXIT_USAGE,
                    note="SW-2: --project %r must be rejected, not used as a path" % bad)
                self.assertIn("invalid project id", body["error"]["message"])


# ======================================================================================
# F-01: slugify keeps non-ASCII names distinct; create reuse requires exact identity
# ======================================================================================

class SlugifyTests(ReviewCoreCase):
    def test_ascii_slug_is_unchanged(self):
        self.assertEqual(self.lib.slugify("My Big Project!!"), "my-big-project")
        self.assertEqual(self.lib.slugify("  UPPER_case  "), "upper-case")
        self.assertEqual(self.lib.slugify("!!!"), "project",
                         msg="F-01: the documented fallback for a name with no "
                             "alphanumerics stays 'project'")
        self.assertLessEqual(len(self.lib.slugify("a" * 80)), 40)

    def test_non_ascii_names_are_stable_and_distinct(self):
        chinese_a = self.lib.slugify("市场调研")
        chinese_b = self.lib.slugify("市场分析")
        self.assertNotEqual(chinese_a, chinese_b,
                            msg="F-01: distinct Chinese names must not collapse to one slug")
        self.assertRegex(chinese_a, r"^project-[0-9a-f]{12}$")
        self.assertEqual(chinese_a, self.lib.slugify("市场调研"),
                         msg="F-01: the non-ASCII slug must be stable for the same name")
        self.assertNotEqual(self.lib.slugify("Проект"), self.lib.slugify("Проект два"),
                            msg="F-01: non-ASCII non-Chinese names must differ too")
        self.assertLessEqual(len(chinese_a), 40)

    def test_new_project_id_stays_contract_conformant(self):
        for name in ("市场调研", "Проект", "Agent Swarm Protocol"):
            with self.subTest(name=name):
                project_id = self.lib.new_project_id(name)
                self.assertRegex(project_id, helpers.PROJECT_ID_RE)
                self.assertRegex(project_id, r"^[\x21-\x7e]+$",
                                 msg="F-01: ids are path tokens and must stay ASCII")


class CreateIdentityCLITests(helpers.SwarmTestCase):
    def setUp(self):
        super().setUp()
        self.assert_ok(self.cli("init_swarm.py", "init", project=False), "init_swarm")

    def create(self, name, goal, agent=None):
        return self.assert_ok(
            self.cli("discover_project.py", "create", "--name", name,
                     "--goal-statement", goal, project=False, agent=agent),
            "discover_project")

    def test_distinct_chinese_names_are_not_merged(self):
        first = self.create("市场调研", "调研市场")
        second = self.create("市场分析", "分析市场")
        self.assertEqual(helpers.find_first_key(first, "action"), "created")
        self.assertEqual(helpers.find_first_key(second, "action"), "created",
                         msg="F-01: unrelated Chinese project names must not be reused")
        self.assertNotEqual(helpers.find_first_key(first, "project_id"),
                            helpers.find_first_key(second, "project_id"))
        project_dirs = sorted(p for p in (self.home / "projects").glob("P-*")
                              if p.is_dir())
        self.assertEqual(len(project_dirs), 2,
                         msg="F-01: two unrelated Chinese names must produce two projects")

    def test_same_chinese_name_is_reused(self):
        first = self.create("市场调研", "调研市场")
        second = self.create("市场调研", "调研市场")
        self.assertEqual(helpers.find_first_key(second, "action"), "reused")
        self.assertEqual(helpers.find_first_key(first, "project_id"),
                         helpers.find_first_key(second, "project_id"),
                         msg="F-01: the same name+goal must still reuse its project")
        self.assertEqual(len([p for p in (self.home / "projects").glob("P-*")
                              if p.is_dir()]), 1)

    def test_identical_goal_different_name_is_still_reused(self):
        first = self.create("Alpha Build", "同一份目标文本")
        second = self.create("Beta Build", "同一份目标文本")
        self.assertEqual(helpers.find_first_key(second, "action"), "reused",
                         msg="CONTRACT A4: an *identical* goal must still reuse the project")
        self.assertEqual(helpers.find_first_key(first, "project_id"),
                         helpers.find_first_key(second, "project_id"))

    def test_fuzzy_goal_similarity_does_not_silently_reuse(self):
        goal_a = "把数据库迁移到新的服务器并验证备份恢复"
        goal_b = "把数据库迁移到新的服务器并验证备份恢复流程"
        similarity = helpers.require_swarmlib().text_similarity(goal_a, goal_b)
        self.assertGreaterEqual(
            similarity, 0.9,
            msg="test precondition: the pair must have looked 'similar' (was %r)"
                % (similarity,))
        first = self.create("迁移 Alpha", goal_a)
        second = self.create("迁移 Beta", goal_b)
        self.assertEqual(helpers.find_first_key(second, "action"), "created",
                         msg="F-01: fuzzy similarity alone must not silently reuse a "
                             "project (0.9+ similarity, different identity)")
        self.assertNotEqual(helpers.find_first_key(first, "project_id"),
                            helpers.find_first_key(second, "project_id"))


# ======================================================================================
# F-02: goal normalization unifies separators before stripping the wrapper prefix
# ======================================================================================

class GoalNormalizationTests(ReviewCoreCase):
    def test_backslash_and_slash_agent_swarm_prefix_share_identity(self):
        variants = [
            "\\agent-swarm: X",
            "agent-swarm: X",
            "/agent-swarm: X",
            "/agent-swarm X",
            "agent-swarm X",
        ]
        normalized = {self.lib.normalize_goal(text) for text in variants}
        self.assertEqual(normalized, {"x"},
                         msg="F-02: every agent-swarm wrapper must normalize to the bare "
                             "goal, got %r" % (normalized,))
        keys = {self.lib.goal_key(text) for text in variants}
        self.assertEqual(len(keys), 1,
                         msg="F-02: wrapper variants must share one goal_key, got %r" % (keys,))

    def test_application_and_slash_prefix_variants_share_identity(self):
        variants = [
            "应用agent-swarm 执行：X",
            "用 agent-swarm 执行：X",
            "请用 agent-swarm 执行:X",
            "agent-swarm X",
        ]
        normalized = {self.lib.normalize_goal(text) for text in variants}
        self.assertEqual(normalized, {"x"},
                         msg="F-02: the Chinese invocation wrapper must collapse to the "
                             "bare goal, got %r" % (normalized,))

    def test_separators_are_unified_before_prefix_stripping(self):
        backslash = "把D:\\edrop 下的产品都各自做一个对应的视频"
        forward = "把D:/edrop 下的产品都各自做一个对应的视频"
        self.assertEqual(self.lib.normalize_goal(backslash),
                         self.lib.normalize_goal(forward))
        self.assertNotIn("\\", self.lib.normalize_goal(backslash))
        self.assertEqual(self.lib.goal_key("\\agent-swarm: 同一目标"),
                         self.lib.goal_key("agent-swarm: 同一目标"))


class GoalIdentityCLITests(helpers.SwarmTestCase):
    def setUp(self):
        super().setUp()
        self.assert_ok(self.cli("init_swarm.py", "init", project=False), "init_swarm")

    def enter(self, text, agent):
        return self.assert_ok(
            self.cli("discover_project.py", "enter", "--goal-text", text,
                     "--capabilities", "implementation", agent=agent, client="dsh"),
            "discover_project")

    def test_backslash_prefixed_goal_enters_the_same_project(self):
        first = self.enter("\\agent-swarm: 把数据迁移到新服务器", "A-f02-norm-0")
        second = self.enter("agent-swarm: 把数据迁移到新服务器", "A-f02-norm-1")
        self.assertEqual(helpers.find_first_key(first, "project_id"),
                         helpers.find_first_key(second, "project_id"),
                         msg="F-02: \\agent-swarm: X and agent-swarm: X must share one project")
        self.assertEqual(helpers.find_first_key(first, "goal_key"),
                         helpers.find_first_key(second, "goal_key"))
        project_dirs = [p for p in (self.home / "projects").glob("P-*") if p.is_dir()]
        self.assertEqual(len(project_dirs), 1,
                         msg="F-02: a wrapper difference must not split the project, got %r"
                             % ([p.name for p in project_dirs],))


if __name__ == "__main__":
    unittest.main(verbosity=2)
