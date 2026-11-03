"""End-to-end acceptance tests for the agent-swarm skill, driven only through its CLI.

Source of truth: D:\\agentswarm\\_build\\CONTRACT.md §7 (CLI), §8 (scoring/decay),
§9 (validation), §11 (required coverage, maps design §15) and §13 (Amendments v1.1:
A1 create --force, A2 claim_task start, A3 retry counter, A4 project update + create-reuse,
A5 verifier identity, A6 prune AND, A7 handoff sequence scope, A9 lint additions, A10 links[] shape, A11 templates under <project>/templates/,
A12 BOM-tolerant input reads + UTF-8-safe --json stdout, A13 client fallback to the agent
registry, A14 home resolution never defaults inside the skill directory, A15 one-command
`enter` convergence with deterministic P-goal identity, A16 shared-drive cross-machine
semantics: staggered entry, follow/wait, takeover_ready, random pickup, verify-share).

Every test:
  * runs inside its own ``tempfile.mkdtemp()`` swarm home (added in ``tearDown``);
  * invokes ``sys.executable scripts/<script>.py`` with ``--json``;
  * asserts the exit code *and* the JSON envelope (``ok`` / ``error.code`` / ``data``),
    never human-readable output;
  * includes the exact command line, stdout and stderr in every assertion message.

Run from the skill root: ``python -m unittest discover -s tests -v``.
If scripts/ has not been written yet each test skips with ``blocked: scripts/x.py missing``.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

try:
    import helpers
except ImportError:  # pragma: no cover - direct `python tests/test_acceptance.py`
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import helpers


# ======================================================================================
# base: one initialized temp home per test + CLI flow helpers
# ======================================================================================

class SwarmCLITestCase(helpers.SwarmTestCase):
    PROJECT_NAME = "Acceptance Swarm Project"
    GOAL = "Deliver a contract-conformant agent swarm skill package."
    ALL_CAPS = "research,design,implementation,testing,integration,verification,documentation,operations"

    DEFAULT_TASK = {
        "title": "Do the thing",
        "type": "implementation",
        "objective": "Produce a verified artifact for the swarm.",
        "inputs": ["agent-swarm-skill-design.md"],
        "outputs": ["artifacts/report.md"],
        "dependencies": [],
        "acceptance_criteria": ["artifact exists and was verified"],
        "required_capabilities": ["implementation"],
        "estimated_cost": 2,
        "priority": 50,
        "benefit": 60,
        "risk_level": "low",
    }

    def setUp(self):
        super().setUp()
        self.init_home()

    # -- home / project ---------------------------------------------------------------

    def init_home(self, home=None):
        result = self.cli("init_swarm.py", "init", project=False, home=home)
        return self.assert_ok(result, "init_swarm")

    def create_project(self, name=None, goal=None, agent=None, phase=None, force_new=False,
                       deliverables=None, acceptance=None):
        args = ["create", "--name", name or self.PROJECT_NAME, "--goal-statement", goal or self.GOAL]
        if phase:
            args += ["--phase", phase]
        if force_new:
            args.append("--force-new")
        if deliverables:
            args += ["--deliverables", deliverables]
        if acceptance:
            args += ["--acceptance", acceptance]
        result = self.cli("discover_project.py", *args, project=False, agent=agent)
        body = self.assert_ok(result, "discover_project")
        project_id = helpers.find_first_key(body, "project_id")
        self.assertIsNotNone(project_id, msg=result.describe("CONTRACT §7.3: create response has no project_id"))
        self.project = project_id
        return body

    def join_agent(self, agent=None, capabilities=None, name=None, client=None):
        args = ["join", "--capabilities", capabilities or self.ALL_CAPS]
        if name:
            args += ["--name", name]
        result = self.cli("discover_project.py", *args, agent=agent, client=client)
        return self.assert_ok(result, "discover_project")

    def project_dir(self):
        self.assertIsNotNone(self.project, msg="test bug: no project created yet")
        return helpers.project_dir(self.home, self.project)

    # -- tasks -------------------------------------------------------------------------

    def task_draft(self, **overrides):
        draft = json.loads(json.dumps(self.DEFAULT_TASK))
        draft.update(overrides)
        return draft

    def create_task(self, *, ready=False, dedup_mode=None, agent=None, expect_failure=False,
                    stem="task", **overrides):
        title = overrides.get("title") or self.DEFAULT_TASK["title"]
        if "outputs" not in overrides:
            slug = re.sub(r"[^a-z0-9]+", "-", str(title).lower()).strip("-") or "task"
            overrides["outputs"] = ["artifacts/%s.md" % slug]
        if "objective" not in overrides:
            overrides["objective"] = "Produce the verified artifact described by this task: %s." % title
        draft = self.task_draft(**overrides)
        draft_path = self.write_json(self.next_draft_path(stem), draft)
        args = ["create", "--file", str(draft_path)]
        if ready:
            args.append("--ready")
        if dedup_mode:
            args += ["--dedup-mode", dedup_mode]
        result = self.cli("validate_task.py", *args, agent=agent)
        if expect_failure:
            return result
        body = self.assert_ok(result, "validate_task")
        self.last_body = body
        task_id = helpers.find_first_key(body, "task_id")
        self.assertIsNotNone(task_id, msg=result.describe("CONTRACT §7.4: create response has no task_id"))
        self.assertRegex(task_id, helpers.TASK_ID_RE)
        return task_id

    def task_doc(self, task_id):
        return helpers.read_task(self.home, self.project, task_id)

    # -- claim lifecycle ---------------------------------------------------------------

    def claim(self, task_id, lease=None, takeover=False, agent=None, client=None):
        args = ["claim", "--task", task_id]
        if lease is not None:
            args += ["--lease", str(lease)]
        if takeover:
            args.append("--takeover")
        return self.cli("claim_task.py", *args, agent=agent, client=client)

    def claim_ok(self, task_id, lease=None, takeover=False, agent=None, client=None):
        result = self.claim(task_id, lease=lease, takeover=takeover, agent=agent, client=client)
        return self.assert_ok(result, "claim_task"), result

    def renew(self, task_id, lease=None, agent=None):
        args = ["renew", "--task", task_id]
        if lease is not None:
            args += ["--lease", str(lease)]
        return self.cli("claim_task.py", *args, agent=agent)

    def release(self, task_id, reason, agent=None):
        return self.cli("claim_task.py", "release", "--task", task_id, "--reason", reason, agent=agent)

    # -- lint --------------------------------------------------------------------------

    def lint_result(self, strict=False):
        args = ["lint"] + (["--strict"] if strict else [])
        return self.cli("validate_task.py", *args)

    def assert_lint_clean(self, note=""):
        result = self.lint_result()
        body = self.assert_ok(result, "validate_task", note=note or "lint must exit 0")
        errors = body["data"].get("errors", [])
        self.assertEqual(errors, [], msg=result.describe("%s: CONTRACT §7.4 lint errors: %r"
                                                         % (note or "lint must be clean", errors)))
        return body


# ======================================================================================
# init_swarm.py / swarm.py — CONTRACT §7.1 §7.2 §7.9
# ======================================================================================

class InitAndHomeTests(SwarmCLITestCase):
    def test_init_creates_layout_and_config(self):
        self.assertTrue((self.home / ".lock").is_dir(), msg="CONTRACT §2.1: init creates <home>/.lock/")
        self.assertTrue((self.home / "projects").is_dir(), msg="CONTRACT §2.1: init creates <home>/projects/")
        config_path = self.home / "swarm.config.json"
        self.assertTrue(config_path.is_file(), msg="CONTRACT §7.2: init writes swarm.config.json if absent")
        config = helpers.read_json_file(config_path)
        self.assertEqual(config.get("version"), 1, msg="CONTRACT §4.1: config version 1")

    def test_init_is_idempotent(self):
        self.init_home()  # asserts exit 0 + envelope; init must be safely repeatable
        self.assertTrue((self.home / "projects").is_dir())

    def test_check_ok_on_initialized_home(self):
        result = self.cli("init_swarm.py", "check", project=False)
        self.assert_ok(result, "init_swarm")

    def test_doctor_exits_zero(self):
        result = self.cli("swarm.py", "doctor", project=False)
        self.assert_ok(result, "swarm")

    def test_home_flag_beats_environment(self):
        other_home = self.home / "decoy-home"
        other_home.mkdir()
        result = self.cli("swarm.py", "home", project=False, env={"AGENT_SWARM_HOME": str(other_home)})
        body = self.assert_ok(result, "swarm")
        resolved = helpers.find_first_key(body, "home")
        self.assertIsNotNone(resolved, msg=result.describe("CONTRACT §7.9: 'home' prints the resolved home"))
        self.assertEqual(Path(str(resolved)).resolve(), self.home.resolve(),
                         msg="CONTRACT §2: --home must take precedence over AGENT_SWARM_HOME")
        self.assertEqual(helpers.find_first_key(body, "home_source"), "flag",
                         msg="CONTRACT §13 A14: --home must report home_source 'flag'")

    def test_version_command(self):
        result = self.cli("swarm.py", "version", project=False)
        body = self.assert_ok(result, "swarm")
        self.assertIsNotNone(helpers.find_first_key(body, "version"),
                             msg=result.describe("CONTRACT §7.9: version prints the skill version"))

    def test_read_only_command_with_missing_home_exits_4(self):
        missing = self.home / "does-not-exist-home"
        result = self.cli("discover_project.py", "list", project=False, home=missing)
        self.assert_failure(result, code="HOME_UNAVAILABLE", exit_codes=(4,))

    def test_json_mode_stdout_is_one_json_object(self):
        invocations = (
            ("init_swarm.py", ("check",), False),
            ("swarm.py", ("home",), False),
            ("swarm.py", ("version",), False),
            ("swarm.py", ("status",), False),
            ("discover_project.py", ("list",), False),
        )
        for script, args, needs_project in invocations:
            with self.subTest(script=script, args=args):
                result = self.cli(script, *args, project=(self.project if needs_project else False))
                self.assert_ok(result, script.replace(".py", ""))
                # assert_ok already reparsed stdout; this re-asserts single-object purity
                self.assertIsInstance(result.parse(), dict)


# ======================================================================================
# CONTRACT §13 A14 — home resolution never defaults inside the skill directory
# ======================================================================================

class HomeResolutionTests(SwarmCLITestCase):
    def _fake_user_home(self):
        path = self.home / "fake-user-home"
        path.mkdir(exist_ok=True)
        return path

    @staticmethod
    def _inside(child, parent):
        child = Path(child).resolve()
        parent = Path(parent).resolve()
        return child == parent or parent in child.parents

    def test_default_home_is_outside_skill_root(self):
        fake_home = self._fake_user_home()
        env = {"HOME": str(fake_home), "USERPROFILE": str(fake_home)}
        result = self.cli("swarm.py", "home", project=False, home=False,
                          cwd=str(helpers.SKILL_ROOT), env=env)
        body = self.assert_ok(result, "swarm")
        self.assertEqual(helpers.find_first_key(body, "home_source"), "default",
                         msg="CONTRACT §13 A14: no flag/env/config/cwd home -> source 'default'")
        resolved = Path(str(helpers.find_first_key(body, "home")))
        self.assertEqual(resolved.resolve(), (fake_home / ".agent-swarm").resolve(),
                         msg="CONTRACT §13 A14: default home is ~/.agent-swarm")
        self.assertFalse(self._inside(resolved, helpers.SKILL_ROOT),
                         msg="CONTRACT §13 A14: resolved home must never be inside the skill root")

        env_home = self.home / "env-swarm-home"
        env_home.mkdir()
        result = self.cli("swarm.py", "home", project=False, home=False,
                          cwd=str(helpers.SKILL_ROOT),
                          env={"HOME": str(fake_home), "USERPROFILE": str(fake_home),
                               "AGENT_SWARM_HOME": str(env_home)})
        body = self.assert_ok(result, "swarm")
        self.assertEqual(helpers.find_first_key(body, "home_source"), "env")
        self.assertEqual(Path(str(helpers.find_first_key(body, "home"))).resolve(), env_home.resolve())

    def test_cwd_home_requires_existing_directory(self):
        fake_home = self._fake_user_home()
        project_cwd = self.home / "project-cwd"
        project_cwd.mkdir()
        env = {"HOME": str(fake_home), "USERPROFILE": str(fake_home)}

        (project_cwd / ".agent-swarm").mkdir()
        result = self.cli("swarm.py", "home", project=False, home=False,
                          cwd=str(project_cwd), env=env)
        body = self.assert_ok(result, "swarm")
        self.assertEqual(helpers.find_first_key(body, "home_source"), "cwd",
                         msg="CONTRACT §13 A14: an existing <cwd>/.agent-swarm -> source 'cwd'")
        self.assertEqual(Path(str(helpers.find_first_key(body, "home"))).resolve(),
                         (project_cwd / ".agent-swarm").resolve())

        shutil.rmtree(str(project_cwd / ".agent-swarm"))
        result = self.cli("swarm.py", "home", project=False, home=False,
                          cwd=str(project_cwd), env=env)
        body = self.assert_ok(result, "swarm")
        self.assertNotEqual(helpers.find_first_key(body, "home_source"), "cwd",
                            msg="CONTRACT §13 A14: a missing <cwd>/.agent-swarm must not be chosen")
        self.assertNotEqual(Path(str(helpers.find_first_key(body, "home"))).resolve(),
                            (project_cwd / ".agent-swarm").resolve())
        self.assertEqual(helpers.find_first_key(body, "home_source"), "default")

    def test_doctor_warns_for_home_inside_skill_root(self):
        inside_home = Path(tempfile.mkdtemp(prefix=".agent-swarm-a14-", dir=str(helpers.SKILL_ROOT)))
        self.addCleanup(shutil.rmtree, str(inside_home), True)
        self.init_home(home=str(inside_home))
        result = self.cli("swarm.py", "doctor", project=False, home=str(inside_home))
        body = self.assert_ok(result, "swarm")
        dumped = json.dumps(body, ensure_ascii=False).lower()
        self.assertIn("warn", dumped,
                      msg="CONTRACT §13 A14: doctor must warn (not fail) for a home inside the skill root")


# ======================================================================================
# design §15.1 — same-goal discovery reuses the project (CONTRACT §11.1, §7.3)
# ======================================================================================

class DiscoveryTests(SwarmCLITestCase):
    def test_same_goal_reuses_project(self):
        first = self.create_project()
        project_id = self.project
        self.assertRegex(project_id, helpers.PROJECT_ID_RE)
        self.assertEqual(helpers.find_first_key(first, "action"), "created",
                         msg="CONTRACT §7.3: first create has action=created")

        second = self.create_project(agent="A-test-02")
        self.assertEqual(self.project, project_id, msg="CONTRACT §7.3/§11.1: same goal must reuse the project")
        self.assertEqual(helpers.find_first_key(second, "action"), "reused",
                         msg="CONTRACT §7.3: reused projects answer action=reused")

        listing = self.cli("discover_project.py", "list", project=False)
        self.assert_ok(listing, "discover_project")
        listed = helpers.collect_ids(listing.parse(), helpers.PROJECT_ID_RE)
        self.assertEqual(listed, {project_id}, msg=listing.describe("CONTRACT §11.1: no duplicate project init"))

        search = self.cli("discover_project.py", "search", "--goal-text", self.GOAL, project=False)
        search_body = self.assert_ok(search, "discover_project")
        candidates = helpers.find_first_key(search_body, "candidates") or []
        self.assertTrue(any(isinstance(c, dict) and c.get("project_id") == project_id for c in candidates),
                        msg=search.describe("CONTRACT §7.3: search must rank the matching project"))

    def test_reuse_by_goal_similarity_across_different_names(self):
        # CONTRACT §13 A4: reuse when normalized name matches OR goal similarity >= 0.9.
        self.create_project(name="Alpha Build", goal=self.GOAL)
        project_id = self.project
        body = self.create_project(name="Beta Build", goal=self.GOAL, agent="A-test-02")
        self.assertEqual(self.project, project_id,
                         msg="CONTRACT §13 A4: identical goal under a different name must be reused")
        self.assertEqual(helpers.find_first_key(body, "action"), "reused")

    def test_goal_file_accepts_bare_and_wrapped_goal(self):
        # CONTRACT §7.3/§13 clarification: --goal-file is a bare goal object or {"goal": {...}}.
        self.create_project(name="Goal File Alpha")
        goal = {
            "statement": "Ship the goal-file project from a bare goal object.",
            "outcomes": ["an outcome"],
            "deliverables": ["artifacts/goal-file.md"],
            "acceptance_criteria": ["goal file accepted"],
            "constraints": [],
            "risks": [],
        }
        bare_path = self.write_json(self.next_draft_path("goal"), goal)
        result = self.cli("discover_project.py", "create", "--name", "Bare goal file project",
                          "--goal-file", str(bare_path), project=False, agent="A-test-02")
        bare_body = self.assert_ok(result, "discover_project")
        self.assertEqual(helpers.find_first_key(bare_body, "action"), "created")

        self.project = helpers.find_first_key(bare_body, "project_id")
        wrapped_goal = {
            "statement": "A completely different wrapped goal about JSON envelope validation.",
            "outcomes": ["wrapped outcome"],
            "deliverables": ["artifacts/wrapped.md"],
            "acceptance_criteria": ["wrapped goal accepted"],
            "constraints": [],
            "risks": [],
        }
        wrapped_path = self.write_json(self.next_draft_path("goal"), {"goal": wrapped_goal})
        result = self.cli("discover_project.py", "create", "--name", "Wrapped goal file project",
                          "--goal-file", str(wrapped_path), project=False, agent="A-test-02")
        wrapped_body = self.assert_ok(result, "discover_project")
        project_id = helpers.find_first_key(wrapped_body, "project_id")
        self.assertNotEqual(project_id, helpers.find_first_key(bare_body, "project_id"))
        self.project = project_id
        project = helpers.read_project(self.home, project_id)
        self.assertEqual((project.get("goal") or {}).get("statement"), wrapped_goal["statement"],
                         msg="CONTRACT §13 clarification: wrapped {\"goal\": {...}} is accepted")

    def test_force_new_creates_a_second_project(self):
        self.create_project()
        first_id = self.project
        body = self.create_project(force_new=True)
        self.assertNotEqual(self.project, first_id, msg="CONTRACT §7.3: --force-new creates a new project")
        self.assertEqual(helpers.find_first_key(body, "action"), "created")
        self.assertRegex(self.project, helpers.PROJECT_ID_RE)

    def test_join_registers_agent_and_emits_event_once(self):
        self.create_project()
        self.join_agent()
        agent_path = self.project_dir() / "agents" / ("%s.json" % self.AGENT)
        self.assertTrue(agent_path.is_file(), msg="CONTRACT §2.2: join upserts agents/<agent_id>.json")
        agent = helpers.read_json_file(agent_path)
        self.assertEqual(agent.get("agent_id"), self.AGENT)
        self.assertEqual(agent.get("client"), self.CLIENT)
        self.assertIn("implementation", agent.get("capabilities") or [])
        self.assertRegex(str(agent.get("last_seen")), helpers.TS_RE)
        self.assertEqual(helpers.count_events(self.project_dir(), "agent.joined"), 1)
        self.join_agent()
        self.assertEqual(helpers.count_events(self.project_dir(), "agent.joined"), 1,
                         msg="CONTRACT §7.3: agent.joined emitted only the first time")

    def test_link_projects_appends_link(self):
        self.create_project()
        first_id = self.project
        self.create_project(force_new=True)
        second_id = self.project
        self.project = first_id
        result = self.cli("discover_project.py", "link", "--to", second_id,
                          "--relation", "related", "--reason", "same goal, split scope")
        self.assert_ok(result, "discover_project")
        project = helpers.read_project(self.home, first_id)
        self.assertTrue(project.get("links"), msg="CONTRACT §7.3: link appends to PROJECT.json links")
        self.assertEqual(helpers.count_events(self.project_dir(), "project.linked"), 1)


# ======================================================================================
# CONTRACT §13 A4 — discover_project.py update + create-reuse rule
# ======================================================================================

class ProjectUpdateTests(SwarmCLITestCase):
    def setUp(self):
        super().setUp()
        self.create_project()
        self.join_agent()

    def update(self, *args, agent=None):
        return self.cli("discover_project.py", "update", *args, agent=agent)

    def test_phase_update_emits_updated_and_phase_changed(self):
        before = helpers.read_project(self.home, self.project)
        result = self.update("--phase", "implementation", "--expect-version", str(before["version"]),
                             "--reason", "start implementation")
        self.assert_ok(result, "discover_project")
        project = helpers.read_project(self.home, self.project)
        self.assertEqual(project.get("phase"), "implementation")
        self.assertEqual(project.get("version"), before["version"] + 1,
                         msg="CONTRACT §13 A4: project update is a CAS write on PROJECT.json")
        self.assertEqual(helpers.count_events(self.project_dir(), "project.updated"), 1)
        self.assertEqual(helpers.count_events(self.project_dir(), "project.phase_changed"), 1)

    def test_status_completed_emits_project_completed(self):
        before = helpers.read_project(self.home, self.project)
        result = self.update("--status", "completed", "--expect-version", str(before["version"]),
                             "--reason", "all delivery is verified")
        self.assert_ok(result, "discover_project")
        project = helpers.read_project(self.home, self.project)
        self.assertEqual(project.get("status"), "completed")
        self.assertEqual(helpers.count_events(self.project_dir(), "project.updated"), 1)
        self.assertEqual(helpers.count_events(self.project_dir(), "project.completed"), 1)

    def test_update_requires_a_change_field(self):
        # CONTRACT §13 A15.3: at least one of --status/--phase/--plan-version/--goal-file is
        # required. --reason stays required for status/phase/plan changes (A4) and is optional
        # only for --goal-file (A15.3).
        no_change = self.update("--expect-version", "1", "--reason", "nothing to change")
        self.assert_failure(no_change, exit_codes=(2,),
                            note="CONTRACT §13 A15.3: at least one of "
                                 "--status/--phase/--plan-version/--goal-file is required")
        no_reason = self.update("--phase", "integration", "--expect-version", "1")
        self.assert_failure(no_reason, exit_codes=(2,),
                            note="CONTRACT §13 A4/A15.3: --reason is required when changing "
                                 "--status/--phase/--plan-version (optional only for --goal-file)")

    def test_update_cas_conflict(self):
        result = self.update("--phase", "integration", "--expect-version", "999", "--reason", "stale view")
        self.assert_failure(result, code="VERSION_CONFLICT", exit_codes=(3,),
                            note="CONTRACT §13 A4: CAS on PROJECT.json -> VERSION_CONFLICT")

    def test_archived_project_is_not_reused(self):
        project_id = self.project
        project = helpers.read_project(self.home, project_id)
        self.assert_ok(self.update("--status", "archived", "--expect-version", str(project["version"]),
                                   "--reason", "closing this project"), "discover_project")
        body = self.create_project(agent="A-test-02")
        self.assertNotEqual(self.project, project_id,
                            msg="CONTRACT §13 A4: archived projects are never reused")
        self.assertEqual(helpers.find_first_key(body, "action"), "created")


# ======================================================================================
# design §15.2 — autonomous decomposition + lint (CONTRACT §11.2, §7.4)
# ======================================================================================

class DecompositionTests(SwarmCLITestCase):
    def test_three_tasks_with_dependencies_lint_clean(self):
        self.create_project()
        self.join_agent()
        first = self.create_task(title="Design the task-board protocol", type="design",
                                 outputs=["protocols/task-market.md"],
                                 acceptance_criteria=["every transition is defined"],
                                 required_capabilities=["design"], ready=True)
        second = self.create_task(title="Implement the task-board protocol", type="implementation",
                                  dependencies=[first], outputs=["scripts/validate_task.py"],
                                  acceptance_criteria=["implementation passes its tests"],
                                  required_capabilities=["implementation"])
        third = self.create_task(title="Verify the task-board protocol", type="verification",
                                 dependencies=[first, second], outputs=["artifacts/verification.md"],
                                 acceptance_criteria=["verification report is recorded"],
                                 required_capabilities=["verification"])
        self.assertEqual([first, second, third], ["T-001", "T-002", "T-003"],
                         msg="CONTRACT §3: numeric ids are max+1 starting at T-001")
        self.assertEqual(self.task_doc(first).get("status"), "ready")
        self.assertEqual(self.task_doc(second).get("dependencies"), [first])
        self.assertIsNone(self.task_doc(second).get("claim"))
        self.assert_lint_clean("CONTRACT §11.2: a decomposed board must lint clean")

        listing = self.cli("validate_task.py", "list")
        body = self.assert_ok(listing, "validate_task")
        self.assertEqual(helpers.collect_ids(body, helpers.TASK_ID_RE), {first, second, third})

    def test_check_accepts_valid_draft(self):
        self.create_project()
        draft_path = self.write_json(self.next_draft_path("check"), self.task_draft())
        result = self.cli("validate_task.py", "check", "--file", str(draft_path))
        self.assert_ok(result, "validate_task")

    def test_check_rejects_empty_acceptance_criteria(self):
        self.create_project()
        draft_path = self.write_json(self.next_draft_path("check"), self.task_draft(acceptance_criteria=[]))
        result = self.cli("validate_task.py", "check", "--file", str(draft_path))
        self.assert_failure(result, exit_codes=(2,),
                            note="CONTRACT §4.3: acceptance_criteria must contain >= 1 item")


# ======================================================================================
# design §15.3 — cross-client dedup (CONTRACT §11.3, §7.4)
# ======================================================================================

def bom_json_bytes(obj):
    """Serialize JSON exactly as a Windows/Notepad user would: UTF-8 with a BOM (A12)."""
    return b"\xef\xbb\xbf" + json.dumps(obj, ensure_ascii=False).encode("utf-8")


DEDUP_BASE = {
    "title": "Design the task board protocol",
    "type": "design",
    "objective": "Produce the normative task-board protocol used by every client.",
    "outputs": ["protocols/task-market.md"],
    "acceptance_criteria": ["task-market protocol reviewed"],
    "required_capabilities": ["documentation"],
}


class DedupTests(SwarmCLITestCase):
    def setUp(self):
        super().setUp()
        self.create_project()
        self.join_agent()

    def test_strict_dedup_rejects_duplicate(self):
        self.create_task(**DEDUP_BASE)
        duplicate = self.create_task(expect_failure=True, dedup_mode="strict", **DEDUP_BASE)
        body = self.assert_failure(duplicate, code="DUPLICATE_TASK", exit_codes=(3,),
                                   note="CONTRACT §7.4: strict dedup -> DUPLICATE_TASK (exit 3)")
        details = body.get("error", {}).get("details")
        self.assertTrue(details, msg=duplicate.describe("CONTRACT §7.4: DUPLICATE_TASK carries candidate details"))
        self.assertEqual(helpers.count_events(self.project_dir(), "task.created"), 1,
                         msg="a rejected duplicate must not be written")

    def test_warn_dedup_records_relation(self):
        self.create_task(**DEDUP_BASE)
        task_id = self.create_task(dedup_mode="warn", **DEDUP_BASE)
        doc = self.task_doc(task_id)
        dedup = doc.get("dedup")
        self.assertIsInstance(dedup, dict,
                              msg="CONTRACT §7.4: warn mode records a dedup object on the created task")
        self.assertIn(dedup.get("relation"),
                      ("duplicate_of", "partial_overlap", "related", "independent_verification"))
        self.assertGreaterEqual(float(dedup.get("similarity", 0.0)), 0.6,
                                msg="CONTRACT §7.4: recorded similarity meets the dedup threshold")

    def test_independent_verification_task_is_allowed(self):
        self.create_task(**DEDUP_BASE)
        verify_task = self.create_task(
            dedup_mode="strict",
            title="Independent verification: task board protocol",
            type="verification",
            objective="Produce the normative task-board protocol used by every client.",
            outputs=["protocols/task-market.md", "artifacts/verification-report.md"],
            acceptance_criteria=["independent verification report exists"],
            required_capabilities=["verification"],
        )
        doc = self.task_doc(verify_task)
        dedup = doc.get("dedup")
        self.assertIsInstance(dedup, dict,
                              msg="CONTRACT §7.4/§11.3: an independent-verification task must be allowed with a relation")
        self.assertEqual(dedup.get("relation"), "independent_verification",
                         msg="CONTRACT §7.4: explicit verify/independent wording -> relation independent_verification; got %r"
                             % (dedup.get("relation"),))
        self.assertEqual(helpers.count_events(self.project_dir(), "task.created"), 2)

    def test_force_does_not_bypass_dedup(self):
        # CONTRACT §13 A1: --force bypasses the budget gate but NOT schema/dedup/dependency validation.
        self.create_task(**DEDUP_BASE)
        draft_path = self.write_json(self.next_draft_path("dup"), self.task_draft(**DEDUP_BASE))
        duplicate = self.cli("validate_task.py", "create", "--file", str(draft_path),
                             "--dedup-mode", "strict", "--force")
        self.assert_failure(duplicate, code="DUPLICATE_TASK", exit_codes=(3,),
                            note="CONTRACT §13 A1: --force must not bypass dedup validation")


# ======================================================================================
# design §15.4 — concurrent claim (CONTRACT §11.4, §6.3)
# ======================================================================================

class ConcurrentClaimTests(SwarmCLITestCase):
    def setUp(self):
        super().setUp()
        self.create_project()
        self.join_agent()
        self.task = self.create_task(title="Contended task", outputs=["artifacts/contended.md"],
                                     acceptance_criteria=["contended task finished"], ready=True)

    def test_two_simultaneous_claims_exactly_one_wins(self):
        proc_one, argv_one = self.popen("claim_task.py", "claim", "--task", self.task, "--lease", "60")
        proc_two, argv_two = self.popen("claim_task.py", "claim", "--task", self.task, "--lease", "60")
        results = [self.finish(proc_one, argv_one), self.finish(proc_two, argv_two)]
        exit_codes = sorted(result.returncode for result in results)
        self.assertEqual(exit_codes, [0, 3],
                         msg="CONTRACT §6.3/§11.4: simultaneous claims -> exactly one exit 0 and one exit 3\n%s"
                             % "\n---\n".join(result.describe() for result in results))
        winner = next(result for result in results if result.returncode == 0)
        loser = next(result for result in results if result.returncode == 3)
        self.assert_failure(loser, code="CLAIM_TAKEN", exit_codes=(3,),
                            note="CONTRACT §11.4: the concurrent loser must fail with "
                                 "exit 3 CLAIM_TAKEN, not just any non-zero exit")
        winner_body = self.assert_ok(winner, "claim_task")
        claim = helpers.find_claim_doc(winner_body)
        self.assertIsNotNone(claim, msg=winner.describe("CONTRACT §7.5: claim returns the claim document"))
        self.assertRegex(claim.get("fencing_token", ""), helpers.FENCING_RE)
        self.assertIsInstance(claim.get("claim_seq"), int)
        self.assertGreaterEqual(claim.get("claim_seq"), 1)
        self.assert_failure(loser, code="CLAIM_TAKEN", exit_codes=(3,),
                            note="CONTRACT §6.3: the live-claim conflict path is CLAIM_TAKEN")

        live_claims = helpers.live_claim_files(self.home, self.project)
        self.assertEqual([path.name for path in live_claims], ["%s.json" % self.task],
                         msg="CONTRACT §2.2/§11.4: exactly one live claim file may exist")
        self.assertEqual(helpers.claim_history_files(self.home, self.project), [],
                         msg="a first claim has no history record")

        task = self.task_doc(self.task)
        self.assertEqual(task.get("status"), "claimed")
        self.assertEqual(task.get("claim", {}).get("agent_id"), self.AGENT)
        self.assertEqual(task.get("claim", {}).get("fencing_token"), claim.get("fencing_token"))
        self.assertEqual(helpers.count_events(self.project_dir(), "task.claimed"), 1)

    def test_second_claim_while_live_conflicts(self):
        # CONTRACT §6.3.2: while a live claim file exists, a second claim must take the
        # conflict path -> CLAIM_TAKEN (exit 3), EVEN IF the task status is no longer "ready".
        # (Lead decision: status/dependency errors only when no claim file exists.)
        self.claim_ok(self.task, lease=60)
        second = self.claim(self.task, lease=60)
        self.assert_failure(second, code="CLAIM_TAKEN", exit_codes=(3,),
                            note="CONTRACT §6.3.2: a live claim cannot be claimed twice")
        self.assertEqual(self.task_doc(self.task).get("claim", {}).get("claim_seq"), 1,
                         msg="a refused re-claim must not touch the live claim")
        self.assertEqual(len(helpers.live_claim_files(self.home, self.project)), 1)



# ======================================================================================
# CONTRACT §13 A2 — claim_task.py start: claimed -> in_progress (holder only)
# ======================================================================================

class ClaimStartTests(SwarmCLITestCase):
    def setUp(self):
        super().setUp()
        self.create_project()
        self.join_agent()
        self.join_agent(agent="A-test-02")
        self.task = self.create_task(title="Startable task", outputs=["artifacts/start.md"],
                                     acceptance_criteria=["start works"], ready=True)
        self.claim_ok(self.task, lease=120)

    def start(self, *args, agent=None):
        return self.cli("claim_task.py", "start", "--task", self.task, *args, agent=agent)

    def test_holder_starts_task(self):
        claim_before = helpers.read_live_claim(self.home, self.project, self.task)
        result = self.start("--reason", "begin implementation")
        self.assert_ok(result, "claim_task")
        task = self.task_doc(self.task)
        self.assertEqual(task.get("status"), "in_progress",
                         msg="CONTRACT §13 A2: start moves claimed -> in_progress")
        self.assertEqual(task.get("claim", {}).get("fencing_token"), claim_before.get("fencing_token"),
                         msg="CONTRACT §13 A2: start leaves the claim unchanged")
        after_claim = helpers.read_live_claim(self.home, self.project, self.task)
        self.assertEqual(after_claim.get("status"), "active")
        updated = [event for event in helpers.read_events(self.project_dir())
                   if event.get("type") == "task.updated"]
        self.assertEqual(len(updated), 1,
                         msg="CONTRACT §13 A2/A8: start emits exactly one task.updated event")
        details = updated[0].get("details") or {}
        self.assertEqual(details.get("from"), "claimed")
        self.assertEqual(details.get("to"), "in_progress")

    def test_non_holder_start_rejected(self):
        result = self.start(agent="A-test-02")
        self.assert_failure(result, codes=("LEASE_LOST", "LEASE_EXPIRED"), exit_codes=(3,),
                            note="CONTRACT §13 A2: only the live claim holder may start the task")
        self.assertEqual(self.task_doc(self.task).get("status"), "claimed")

    def test_stale_fencing_after_takeover_rejected(self):
        self.assert_ok(self.renew(self.task, lease=1), "claim_task")
        time.sleep(2.5)  # let the 1s lease expire
        takeover = self.claim(self.task, lease=120, takeover=True, agent="A-test-02")
        self.assert_ok(takeover, "claim_task")
        old_start = self.start(agent=self.AGENT)
        self.assert_failure(old_start, codes=("LEASE_LOST", "LEASE_EXPIRED"), exit_codes=(3,),
                            note="CONTRACT §13 A2: a stale fencing token cannot start the task")
        new_start = self.start(agent="A-test-02")
        self.assert_ok(new_start, "claim_task")
        self.assertEqual(self.task_doc(self.task).get("status"), "in_progress")

    def test_transition_command_cannot_start(self):
        result = self.cli("validate_task.py", "transition", "--task", self.task,
                          "--to", "in_progress", "--reason", "bypass the start command")
        self.assert_failure(result, exit_codes=(2,),
                            note="CONTRACT §13 A2/§7.4: transition must not perform claimed -> in_progress")


# ======================================================================================
# CONTRACT §13 A3 — retry counter write path + RETRY_EXHAUSTED
# ======================================================================================

class RetryTests(SwarmCLITestCase):
    def setUp(self):
        super().setUp()
        self.create_project()
        self.join_agent()

    def fail_task(self, task):
        self.assert_ok(self.cli("validate_task.py", "transition", "--task", task,
                                "--to", "blocked", "--reason", "blocked on a failing dependency"),
                       "validate_task")
        self.assert_ok(self.cli("validate_task.py", "transition", "--task", task,
                                "--to", "failed", "--reason", "tests failed"), "validate_task")
        return self.task_doc(task)

    def update_task(self, task, patch, expected_version):
        patch_path = self.write_json(self.next_draft_path("patch"), patch)
        return self.cli("validate_task.py", "update", "--task", task, "--file", str(patch_path),
                        "--expect-version", str(expected_version))

    def test_retry_increment_and_exhaustion(self):
        task = self.create_task(title="Flaky implementation", ready=True)
        doc = self.fail_task(task)
        self.assertEqual(doc.get("status"), "failed")
        self.assertEqual((doc.get("retry") or {}).get("count"), 0)

        patched = self.update_task(task, {"retry": {"count": 1, "max": 1}}, doc["version"])
        self.assert_ok(patched, "validate_task")
        doc = self.task_doc(task)
        self.assertEqual((doc.get("retry") or {}).get("max"), 1,
                         msg="CONTRACT §13 A3: update may patch retry")

        exhausted = self.cli("validate_task.py", "transition", "--task", task, "--to", "ready",
                             "--reason", "retry once more")
        self.assert_failure(exhausted, code="RETRY_EXHAUSTED", exit_codes=(5,),
                            note="CONTRACT §13 A3: retry.count + 1 > retry.max -> exit 5 RETRY_EXHAUSTED")
        self.assertEqual(self.task_doc(task).get("status"), "failed",
                         msg="a refused retry leaves the task failed")

        reset = self.update_task(task, {"retry": {"count": 0, "max": 3}}, self.task_doc(task)["version"])
        self.assert_ok(reset, "validate_task")
        retried = self.cli("validate_task.py", "transition", "--task", task, "--to", "ready",
                           "--reason", "retry after fixing the test")
        self.assert_ok(retried, "validate_task")
        doc = self.task_doc(task)
        self.assertEqual(doc.get("status"), "ready")
        self.assertEqual((doc.get("retry") or {}).get("count"), 1,
                         msg="CONTRACT §13 A3: failed -> ready increments retry.count")

    def test_blocked_to_ready_does_not_increment_retry(self):
        task = self.create_task(title="Blocked then unblocked", ready=True)
        self.assert_ok(self.cli("validate_task.py", "transition", "--task", task, "--to", "blocked",
                                "--reason", "waiting on an external dependency"), "validate_task")
        self.assert_ok(self.cli("validate_task.py", "transition", "--task", task, "--to", "ready",
                                "--reason", "dependency resolved"), "validate_task")
        self.assertEqual((self.task_doc(task).get("retry") or {}).get("count"), 0,
                         msg="CONTRACT §13 A3: blocking then unblocking does not increment retry")

    def test_update_rejects_invalid_retry_bounds(self):
        task = self.create_task(title="Retry bounds")
        bad = self.update_task(task, {"retry": {"count": 5, "max": 3}}, 1)
        self.assert_failure(bad, exit_codes=(2,),
                            note="CONTRACT §13 A3: retry requires 0 <= count <= max and max >= 1")


# ======================================================================================
# design §15.5 — autonomous selection (CONTRACT §11.5, §7.5, §7.8, §8.1, §8.2)
# ======================================================================================

class SelectionTests(SwarmCLITestCase):
    COMPONENTS = ("capability", "priority", "urgency", "benefit", "cost", "load")

    def setUp(self):
        super().setUp()
        self.create_project(phase="implementation")
        self.join_agent(capabilities="research,documentation")
        self.docs_task = self.create_task(
            title="Document the protocol", type="documentation", outputs=["artifacts/docs.md"],
            acceptance_criteria=["documentation is written"], required_capabilities=["documentation"],
            priority=90, benefit=70, estimated_cost=2, ready=True)
        self.impl_task = self.create_task(
            title="Implement the protocol", type="implementation", outputs=["scripts/impl.py"],
            acceptance_criteria=["implementation is done"], required_capabilities=["implementation"],
            priority=50, benefit=50, estimated_cost=2, ready=True)
        self.blocked_task = self.create_task(
            title="Integration pass", type="integration", dependencies=[self.docs_task],
            outputs=["artifacts/integration.md"], acceptance_criteria=["integration is done"],
            required_capabilities=["integration"], priority=40)

    def available(self):
        result = self.cli("claim_task.py", "available", "--limit", "10")
        return self.assert_ok(result, "claim_task"), result

    def explain(self, task_id):
        result = self.cli("score_tasks.py", "explain", "--task", task_id)
        return self.assert_ok(result, "score_tasks"), result

    def components_of(self, body):
        components = helpers.find_dict_with_keys(body, self.COMPONENTS)
        self.assertIsNotNone(components,
                             msg="CONTRACT §7.8/§8.1: explain must return capability/priority/urgency/"
                                 "benefit/cost/load components; payload=%r" % (body,))
        for key in self.COMPONENTS:
            self.assertIsInstance(components.get(key), (int, float),
                                  msg="component %r must be numeric, got %r" % (key, components.get(key)))
            self.assertGreaterEqual(components[key], 0.0, msg="CONTRACT §8.1: component %r in [0,1]" % key)
            self.assertLessEqual(components[key], 1.0, msg="CONTRACT §8.1: component %r in [0,1]" % key)
        return components

    def test_available_filters_unsatisfied_dependencies(self):
        body, result = self.available()
        ids = helpers.collect_ids(body, helpers.TASK_ID_RE)
        self.assertIn(self.docs_task, ids, msg=result.describe("available must include claimable docs task"))
        self.assertIn(self.impl_task, ids, msg=result.describe("available must include claimable impl task"))
        self.assertNotIn(self.blocked_task, ids,
                         msg="CONTRACT §7.5: tasks with incomplete dependencies are not available")

    def test_recommend_outputs_selection_fields(self):
        result = self.cli("score_tasks.py", "recommend", "--limit", "5", "--seed", "12345")
        body = self.assert_ok(result, "score_tasks")
        selection = helpers.find_dict_with_keys(body, ("exploit_pick", "explore_pick", "recommended"))
        self.assertIsNotNone(selection,
                             msg=result.describe("CONTRACT §8.2: recommend always includes exploit_pick, "
                                                 "explore_pick and recommended"))
        self.assertIsNotNone(helpers.find_first_key(body, "phase_ratio"),
                             msg=result.describe("CONTRACT §8.2: recommend always includes phase_ratio"))
        self.assertIsNotNone(helpers.find_first_key(body, "seed"),
                             msg=result.describe("CONTRACT §8.2: recommend always includes seed"))
        self.assertEqual(helpers.task_id_of(selection.get("exploit_pick")), self.docs_task,
                         msg="CONTRACT §8.1: priority-90 capability-matching task should win exploitation")
        self.assertEqual(helpers.task_id_of(selection.get("explore_pick")), self.impl_task,
                         msg="CONTRACT §8.2: capability coverage < 0.5 -> explore pick")
        self.assertIn(helpers.task_id_of(selection.get("recommended")), {self.docs_task, self.impl_task},
                      msg="CONTRACT §8.2: recommended must be one of the candidate pool")

    def test_explain_components_inputs_and_score_bounds(self):
        before_body, before_result = self.explain(self.docs_task)
        before = self.components_of(before_body)
        self.assertIsNotNone(helpers.find_first_key(before_body, "inputs"),
                             msg=before_result.describe("CONTRACT §7.8: explain shows its inputs"))
        score_node = helpers.find_dict_with_key(before_body, "score")
        if score_node is not None and isinstance(score_node.get("score"), (int, float)):
            score = float(score_node["score"])
            self.assertGreaterEqual(score, -1.0, msg="CONTRACT §8.1: final score in [-1,1]")
            self.assertLessEqual(score, 1.0, msg="CONTRACT §8.1: final score in [-1,1]")
            expected = (before["capability"] * 0.30 + before["priority"] * 0.20 + before["urgency"] * 0.15
                        + before["benefit"] * 0.20 - before["cost"] * 0.10 - before["load"] * 0.05)
            expected = expected / 1.0
            self.assertAlmostEqual(score, expected, places=6,
                                   msg="CONTRACT §8.1: score = (C*.30+P*.20+U*.15+R*.20-K*.10-L*.05)/sum(weights)")

        missing_caps_body, _ = self.explain(self.impl_task)
        self.assertEqual(self.components_of(missing_caps_body)["capability"], 0.0,
                         msg="CONTRACT §8.1: capability = |required ∩ agent| / |required| = 0 when missing")

        self.claim_ok(self.docs_task, lease=120)
        after_body, _ = self.explain(self.docs_task)
        after = self.components_of(after_body)
        self.assertGreater(after["load"], before["load"],
                           msg="CONTRACT §8.1: load = len(agent.current_tasks)/max_concurrency must rise after a claim")


# ======================================================================================
# design §15.6 — dynamic task generation (CONTRACT §11.6, §7.4)
# ======================================================================================

class DynamicTaskTests(SwarmCLITestCase):
    def setUp(self):
        super().setUp()
        self.create_project()
        self.join_agent()
        self.task = self.create_task(title="Initial implementation", outputs=["artifacts/impl.md"],
                                     acceptance_criteria=["initial implementation done"], ready=True)

    def test_dynamic_task_creation_keeps_lint_clean(self):
        self.claim_ok(self.task, lease=120)
        follow_up = self.create_task(title="Follow-up: harden the protocol", type="testing",
                                     dependencies=[self.task], outputs=["tests/test_unit.py"],
                                     acceptance_criteria=["new regression tests pass"],
                                     required_capabilities=["testing"])
        self.assertRegex(follow_up, helpers.TASK_ID_RE)
        self.assert_lint_clean("CONTRACT §11.6: a board with a claimed task and a dynamic follow-up lints clean")

        progress = self.cli("publish_event.py", "emit", "--type", "task.progress",
                            "--task", self.task, "--summary", "halfway through the implementation")
        self.assert_ok(progress, "publish_event")
        self.assert_lint_clean()

        released = self.release(self.task, "pausing to let the follow-up be scheduled")
        self.assert_ok(released, "claim_task")
        task = self.task_doc(self.task)
        self.assertEqual(task.get("status"), "ready", msg="CONTRACT §6.3.7: release -> ready")
        self.assertIsNone(task.get("claim"), msg="CONTRACT §6.3.7: release clears task.claim")
        self.assertEqual(helpers.live_claim_files(self.home, self.project), [])
        self.assertEqual(helpers.count_events(self.project_dir(), "task.released"), 1)


# ======================================================================================
# design §15.7 — failure recovery / expired lease takeover (CONTRACT §11.7, §6.3)
# ======================================================================================

class RecoveryTakeoverTests(SwarmCLITestCase):
    def setUp(self):
        super().setUp()
        self.create_project()
        self.join_agent()
        self.task = self.create_task(title="Recoverable implementation", type="implementation",
                                     outputs=["artifacts/partial.md"],
                                     acceptance_criteria=["artifact survives the takeover"],
                                     required_capabilities=["implementation"], ready=True)

    def _claim_short(self):
        self.claim_ok(self.task, lease=1)
        claim = helpers.read_live_claim(self.home, self.project, self.task)
        self.assertRegex(claim.get("fencing_token", ""), helpers.FENCING_RE)
        return claim

    def _write_partial_artifact(self):
        path = self.project_dir() / "artifacts" / "partial.md"
        helpers.write_text_file(path, "partial work from the interrupted agent\n")
        return path

    def _handoff_draft(self, claim):
        # CONTRACT §13 clarification: handoff drafts may omit generated fields (handoff_id,
        # created_at, version); the engine normalizes them.
        return {
            "project_id": self.project,
            "task_id": self.task,
            "from_agent": self.AGENT,
            "to_agent": None,
            "completed_work": ["wrote the partial artifact"],
            "artifact_paths": ["artifacts/partial.md"],
            "verification": {"status": "partial", "notes": "not verified before interruption"},
            "open_issues": ["task interrupted by lease expiry"],
            "risks": ["partial artifact may be incomplete"],
            "recommended_next_steps": ["take over and finish the artifact"],
            "unverified_assumptions": ["partial artifact content is correct"],
            "claim_fencing_token": claim["fencing_token"],
        }

    def test_holder_can_renew_before_expiry(self):
        self.claim_ok(self.task, lease=60)
        before = helpers.read_live_claim(self.home, self.project, self.task)
        result = self.renew(self.task, lease=120)
        self.assert_ok(result, "claim_task")
        after = helpers.read_live_claim(self.home, self.project, self.task)
        self.assertEqual(after.get("fencing_token"), before.get("fencing_token"),
                         msg="CONTRACT §6.3.6: renew keeps the fencing token")
        self.assertRegex(str(after.get("lease_until")), helpers.TS_RE)
        self.assertGreater(after.get("lease_until"), before.get("lease_until"),
                           msg="CONTRACT §6.3.6: renew extends the lease")
        # v1.13.8: lease-follows-liveness may add auto renewals (details.auto)
        # on top of this manual one; the contract pin is one *manual* renew.
        manual_renews = [event for event in helpers.read_events(self.project_dir())
                         if event.get("type") == "task.renewed"
                         and not (event.get("details") or {}).get("auto")]
        self.assertEqual(len(manual_renews), 1)

    def test_expired_lease_takeover_preserves_work_and_fences_old_agent(self):
        artifact = self._write_partial_artifact()
        old_claim = self._claim_short()

        handoff_path = self.write_json(self.next_draft_path("handoff"), self._handoff_draft(old_claim))
        handoff_result = self.cli("publish_event.py", "handoff", "--file", str(handoff_path))
        handoff_body = self.assert_ok(handoff_result, "publish_event")
        handoff_id = helpers.find_first_key(handoff_body, "handoff_id")
        self.assertIsNotNone(handoff_id, msg=handoff_result.describe("CONTRACT §7.6: handoff allocation returns handoff_id"))
        self.assertRegex(handoff_id, helpers.HANDOFF_ID_RE)

        time.sleep(2.5)  # lease=1s in _claim_short, so the live claim must be expired now

        status_result = self.cli("claim_task.py", "status", "--task", self.task)
        status_body = self.assert_ok(status_result, "claim_task")
        self.assertIs(helpers.find_first_key(status_body, "expired"), True,
                      msg=status_result.describe("CONTRACT §7.5: status reports the expired flag"))

        old_renew = self.renew(self.task, lease=60)
        self.assert_failure(old_renew, codes=("LEASE_LOST", "LEASE_EXPIRED"), exit_codes=(3,),
                            note="CONTRACT §6.3.6: expired claim can no longer be renewed")

        takeover = self.claim(self.task, lease=60, takeover=True, agent="A-test-02")
        takeover_body = self.assert_ok(takeover, "claim_task")
        new_claim = helpers.read_live_claim(self.home, self.project, self.task)
        self.assertEqual(new_claim.get("claim_seq"), old_claim.get("claim_seq", 0) + 1,
                         msg="CONTRACT §6.3.5: takeover allocates the next claim_seq")
        self.assertEqual(new_claim.get("takeover_of"), old_claim.get("fencing_token"),
                         msg="CONTRACT §6.3.5: takeover_of records the old fencing token")
        self.assertEqual(new_claim.get("agent_id"), "A-test-02")
        self.assertRegex(new_claim.get("fencing_token", ""), helpers.FENCING_RE)

        history = helpers.claim_history_files(self.home, self.project)
        self.assertEqual(len(history), 1, msg="CONTRACT §6.3.5: old claim is moved to claims/history")
        history_record = helpers.read_json_file(history[0])
        self.assertEqual(history_record.get("status"), "expired")
        self.assertEqual(history_record.get("claim_seq"), old_claim.get("claim_seq"))
        self.assertEqual(helpers.live_claim_files(self.home, self.project), [history[0].parent.parent / ("%s.json" % self.task)],
                         msg="CONTRACT §2.2: exactly one live claim remains")

        self.assertTrue(artifact.is_file(), msg="CONTRACT §11.7: takeover preserves existing artifacts")
        self.assertEqual(artifact.read_text(encoding="utf-8"), "partial work from the interrupted agent\n")
        handoffs = sorted((self.project_dir() / "handoffs").glob("T-*.json"))
        self.assertEqual(len(handoffs), 1, msg="CONTRACT §11.7/§4.8: handoff is preserved")
        self.assertEqual(helpers.count_events(self.project_dir(), "task.taken_over"), 1)

        old_renew_again = self.renew(self.task, lease=60)
        self.assert_failure(old_renew_again, codes=("LEASE_LOST", "LEASE_EXPIRED"), exit_codes=(3,))
        new_renew = self.renew(self.task, lease=120, agent="A-test-02")
        self.assert_ok(new_renew, "claim_task")

        task = self.task_doc(self.task)
        self.assertEqual(task.get("status"), "claimed")
        self.assertEqual(task.get("claim", {}).get("agent_id"), "A-test-02")


# ======================================================================================
# design §15.8 — real delivery + verification (CONTRACT §11.8, §7.7)
# ======================================================================================

class DeliveryTests(SwarmCLITestCase):
    CRITERIA = ("artifact exists with the expected content", "sha256 matches the recorded hash")

    def setUp(self):
        super().setUp()
        self.create_project()
        self.join_agent()
        self.join_agent(agent="A-test-02")
        self.task = self.create_task(title="Deliver a verified artifact", type="implementation",
                                     outputs=["artifacts/report.md"], acceptance_criteria=list(self.CRITERIA),
                                     required_capabilities=["implementation"], ready=True)
        self.artifact = self.project_dir() / "artifacts" / "report.md"
        helpers.write_text_file(self.artifact, "verified deliverable content\n")
        self.digest, self.size = helpers.sha256_of(self.artifact)
        self.claim_ok(self.task, lease=300)

    def delivery_draft(self, artifacts=None, tests=None, acceptance=None, agent_id=None, task_id=None):
        # CONTRACT §13 clarification: delivery drafts may omit generated fields
        # (delivery_id, status, checks, submitted_at, verified_at, verified_by, version);
        # the engine must normalize them on submit. Only author-supplied content is sent here.
        return {
            "project_id": self.project,
            "task_id": task_id or self.task,
            "agent_id": agent_id or self.AGENT,
            "summary": "Delivered report.md together with its verification evidence.",
            "artifacts": artifacts if artifacts is not None
            else [{"path": "artifacts/report.md", "sha256": self.digest, "bytes": self.size}],
            "tests": tests if tests is not None
            else [{"command": "python -c \"print(1)\"", "exit_code": 0, "result_path": None}],
            "acceptance": acceptance if acceptance is not None
            else [{"criterion": criterion, "passed": True, "evidence": "artifacts/report.md#L1"}
                  for criterion in self.CRITERIA],
            "known_limits": [],
            "follow_ups": [],
        }

    def submit(self, draft_path, task_id=None, agent=None):
        return self.cli("validate_delivery.py", "submit", "--task", task_id or self.task,
                        "--file", str(draft_path), agent=agent)

    def test_submit_check_verify_happy_path(self):
        draft_path = self.write_json(self.next_draft_path("delivery"), self.delivery_draft())

        check = self.cli("validate_delivery.py", "check", "--file", str(draft_path))
        check_body = self.assert_ok(check, "validate_delivery")
        checks = helpers.find_checks_dict(check_body)
        self.assertIsNotNone(checks, msg=check.describe("CONTRACT §4.6/§7.7: check returns the checks map"))
        for key in ("artifacts_exist", "hashes_match", "tests_passed", "acceptance_complete"):
            self.assertIs(checks.get(key), True, msg=check.describe("CONTRACT §7.7: check %r must pass" % key))

        submit = self.submit(draft_path)
        submit_body = self.assert_ok(submit, "validate_delivery")
        delivery_id = helpers.find_first_key(submit_body, "delivery_id")
        self.assertIsNotNone(delivery_id, msg=submit.describe("CONTRACT §7.7: submit allocates a delivery_id"))
        self.assertRegex(delivery_id, helpers.DELIVERY_ID_RE)
        self.assertEqual(self.task_doc(self.task).get("status"), "review",
                         msg="CONTRACT §7.7: submit moves the task to review")
        self.assertEqual(helpers.count_events(self.project_dir(), "delivery.submitted"), 1)

        illegal = self.cli("validate_task.py", "transition", "--task", self.task, "--to", "completed",
                           "--reason", "looks done")
        self.assert_failure(illegal, exit_codes=(2,),
                            note="CONTRACT §5: review -> completed only via a verified delivery")

        dry_run = self.cli("validate_delivery.py", "verify", "--task", self.task,
                           "--by", "A-test-02", "--dry-run")
        self.assert_ok(dry_run, "validate_delivery")
        self.assertEqual(self.task_doc(self.task).get("status"), "review",
                         msg="CONTRACT §7.7.6: --dry-run performs no writes")

        verify = self.cli("validate_delivery.py", "verify", "--task", self.task, "--by", "A-test-02")
        self.assert_ok(verify, "validate_delivery")
        task = self.task_doc(self.task)
        self.assertEqual(task.get("status"), "completed", msg="CONTRACT §5: verified delivery -> completed")
        result = task.get("result") or {}
        self.assertEqual(result.get("verified_by"), "A-test-02")
        self.assertEqual(result.get("delivery_id"), delivery_id)
        artifacts = result.get("artifacts") or []
        self.assertTrue(artifacts, msg="CONTRACT §4.3: completed task result carries artifacts")
        self.assertEqual(artifacts[0].get("sha256"), self.digest,
                         msg="CONTRACT §7.7: verified artifact hash is the real one")
        self.assertEqual(int(artifacts[0].get("bytes")), self.size)

        delivery = helpers.read_delivery(self.home, self.project, delivery_id)
        self.assertEqual(delivery.get("status"), "verified")
        self.assertEqual(delivery.get("verified_by"), "A-test-02")
        self.assertRegex(str(delivery.get("verified_at")), helpers.TS_RE)
        self.assertEqual(helpers.count_events(self.project_dir(), "delivery.verified"), 1)
        self.assertEqual(helpers.count_events(self.project_dir(), "task.completed"), 1)

        terminal = self.cli("validate_task.py", "transition", "--task", self.task, "--to", "ready",
                            "--reason", "reopen a completed task")
        self.assert_failure(terminal, exit_codes=(2,),
                            note="CONTRACT §5: completed is terminal")

    def test_check_rejects_missing_artifact(self):
        draft = self.delivery_draft(artifacts=[{"path": "artifacts/not-there.md",
                                                "sha256": "0" * 64, "bytes": 1}])
        draft_path = self.write_json(self.next_draft_path("delivery"), draft)
        result = self.cli("validate_delivery.py", "check", "--file", str(draft_path))
        self.assert_failure(result, exit_codes=(2,),
                            note="CONTRACT §7.7: absent artifact -> checks false -> exit 2")

    def test_check_rejects_wrong_hash(self):
        draft = self.delivery_draft(artifacts=[{"path": "artifacts/report.md",
                                                "sha256": "0" * 64, "bytes": self.size}])
        draft_path = self.write_json(self.next_draft_path("delivery"), draft)
        result = self.cli("validate_delivery.py", "check", "--file", str(draft_path))
        self.assert_failure(result, exit_codes=(2,),
                            note="CONTRACT §7.7.2: recomputed sha256 must match the recorded value")

    def test_delivery_draft_with_bom_accepted(self):
        # CONTRACT §13 A12: validate_delivery --file must read UTF-8 with BOM.
        draft_path = self.home / "bom-delivery.json"
        draft_path.write_bytes(bom_json_bytes(self.delivery_draft()))
        check = self.cli("validate_delivery.py", "check", "--file", str(draft_path))
        self.assert_ok(check, "validate_delivery")
        submit = self.submit(draft_path)
        submit_body = self.assert_ok(submit, "validate_delivery")
        self.assertIsNotNone(helpers.find_first_key(submit_body, "delivery_id"),
                             msg="CONTRACT §13 A12: BOM'd delivery draft must submit")

    def test_verify_rejects_tampered_delivery(self):
        draft_path = self.write_json(self.next_draft_path("delivery"), self.delivery_draft())
        submit_body = self.assert_ok(self.submit(draft_path), "validate_delivery")
        delivery_id = helpers.find_first_key(submit_body, "delivery_id")
        self.assertIsNotNone(delivery_id)

        delivery_path = self.project_dir() / "delivery" / ("%s.json" % delivery_id)
        tampered = helpers.read_json_file(delivery_path)
        tampered["artifacts"][0]["sha256"] = "0" * 64
        helpers.write_json_file(delivery_path, tampered)

        verify = self.cli("validate_delivery.py", "verify", "--task", self.task, "--by", "A-test-02")
        self.assert_failure(verify, code="ACCEPTANCE_UNMET", exit_codes=(2,),
                            note="CONTRACT §7.7: failed verification -> exit 2 ACCEPTANCE_UNMET")
        self.assertEqual(self.task_doc(self.task).get("status"), "ready",
                         msg="CONTRACT §7.7: failed verification returns the task "
                             "to the ready pool (v1.11 handoff)")
        self.assertEqual(helpers.count_events(self.project_dir(), "delivery.rejected"), 1)

    def test_completed_without_verified_delivery_is_impossible(self):
        illegal = self.cli("validate_task.py", "transition", "--task", self.task, "--to", "completed",
                           "--reason", "claiming completion without a delivery")
        self.assert_failure(illegal, exit_codes=(2,),
                            note="CONTRACT §5: completed requires result.verified_by + a verified delivery")

    def test_verify_identity_falls_back_to_agent(self):
        # CONTRACT §13 A5: --by is the verifier identity; when omitted, --agent is used.
        draft_path = self.write_json(self.next_draft_path("delivery"), self.delivery_draft())
        self.assert_ok(self.submit(draft_path), "validate_delivery")
        verify = self.cli("validate_delivery.py", "verify", "--task", self.task, agent="A-test-02")
        self.assert_ok(verify, "validate_delivery")
        task = self.task_doc(self.task)
        self.assertEqual((task.get("result") or {}).get("verified_by"), "A-test-02",
                         msg="CONTRACT §13 A5: verified_by falls back to --agent when --by is omitted")

    # -- A5 + §7.7.5: high-risk self-verification guard compares verified_by vs submitter --

    def _high_risk_ready_task(self, title, acceptance):
        task = self.create_task(title=title, type="operations", risk_level="high",
                                outputs=["artifacts/high-risk.md"],
                                acceptance_criteria=[acceptance], required_capabilities=["operations"])
        if self.task_doc(task).get("status") == "proposed":
            self.assert_ok(self.cli("validate_task.py", "transition", "--task", task,
                                    "--to", "needs_approval", "--reason", "high risk"), "validate_task")
        self.assertEqual(self.task_doc(task).get("status"), "needs_approval",
                         msg="CONTRACT §5: high-risk task must pass through needs_approval")
        self.assert_ok(self.cli("validate_task.py", "transition", "--task", task, "--to", "ready",
                                "--reason", "approved for execution", "--approve",
                                "--approved-by", "user:test"), "validate_task")
        return task

    def _submit_high_risk_delivery(self, task, submitter, acceptance, artifact_name="high-risk.md"):
        self.claim_ok(task, lease=120, agent=submitter)
        artifact = self.project_dir() / "artifacts" / artifact_name
        helpers.write_text_file(artifact, "high risk change\n")
        digest, size = helpers.sha256_of(artifact)
        draft = self.delivery_draft(
            artifacts=[{"path": "artifacts/" + artifact_name, "sha256": digest, "bytes": size}],
            acceptance=[{"criterion": acceptance, "passed": True,
                         "evidence": "artifacts/%s#L1" % artifact_name}],
            agent_id=submitter, task_id=task)
        draft_path = self.write_json(self.next_draft_path("delivery"), draft)
        self.assert_ok(self.submit(draft_path, task_id=task, agent=submitter), "validate_delivery")
        return draft_path

    def test_high_risk_self_verify_guard_uses_verified_by(self):
        acceptance = "high-risk change verified"
        task = self._high_risk_ready_task("High-risk deployment delivery", acceptance)
        self._submit_high_risk_delivery(task, "A-test-02", acceptance)

        self_verify = self.cli("validate_delivery.py", "verify", "--task", task,
                               "--by", "A-test-02", agent="A-test-02")
        self.assert_failure(self_verify, code="PERMISSION_DENIED", exit_codes=(5,),
                            note="CONTRACT §7.7.5/§13 A5: verified_by == delivery.agent_id -> refused")

        # A different verifier acting through the submitter's CLI session must be allowed:
        # the guard compares verified_by (A-test-01) with delivery.agent_id (A-test-02).
        independent = self.cli("validate_delivery.py", "verify", "--task", task,
                               "--by", "A-test-01", agent="A-test-02")
        self.assert_ok(independent, "validate_delivery")
        self.assertEqual(self.task_doc(task).get("status"), "completed")

    def test_high_risk_allow_self_verify_flag(self):
        acceptance = "high-risk change verified"
        task = self._high_risk_ready_task("High-risk self verified delivery", acceptance)
        self._submit_high_risk_delivery(task, "A-test-02", acceptance, artifact_name="high-risk-2.md")
        allowed = self.cli("validate_delivery.py", "verify", "--task", task,
                           "--by", "A-test-02", "--allow-self-verify", agent="A-test-02")
        self.assert_ok(allowed, "validate_delivery")
        self.assertEqual(self.task_doc(task).get("status"), "completed")


# ======================================================================================
# design §15.9 — permissions and budget (CONTRACT §11.9, §5, §6.4, §7.4)
# ======================================================================================

class PermissionsBudgetTests(SwarmCLITestCase):
    def test_high_risk_task_needs_approval(self):
        self.create_project()
        self.join_agent()
        task = self.create_task(title="Deploy to production", type="operations", risk_level="high",
                                outputs=["artifacts/deploy.md"],
                                acceptance_criteria=["deployment verified"], required_capabilities=["operations"])
        status = self.task_doc(task).get("status")
        self.assertIn(status, ("proposed", "needs_approval"),
                      msg="CONTRACT §5: high-risk tasks are gated through needs_approval")

        direct = self.cli("validate_task.py", "transition", "--task", task, "--to", "ready",
                          "--reason", "straight to ready")
        self.assert_failure(direct, exit_codes=(5,),
                            note="CONTRACT §5: high-risk tasks must pass through needs_approval")

        if status == "proposed":
            pending = self.cli("validate_task.py", "transition", "--task", task, "--to", "needs_approval",
                               "--reason", "high impact action")
            self.assert_ok(pending, "validate_task")
        self.assertEqual(self.task_doc(task).get("status"), "needs_approval")

        without_approval = self.cli("validate_task.py", "transition", "--task", task, "--to", "ready",
                                    "--reason", "try again")
        self.assert_failure(without_approval, exit_codes=(5,),
                            note="CONTRACT §5: needs_approval -> ready requires --approve")

        approved = self.cli("validate_task.py", "transition", "--task", task, "--to", "ready",
                            "--reason", "approved by operator", "--approve", "--approved-by", "user:test")
        self.assert_ok(approved, "validate_task")
        doc = self.task_doc(task)
        self.assertEqual(doc.get("status"), "ready")
        approval = doc.get("approval") or {}
        self.assertIs(approval.get("required"), True)
        self.assertEqual(approval.get("approved_by"), "user:test")
        self.assertRegex(str(approval.get("approved_at")), helpers.TS_RE)
        self.assertEqual(helpers.count_events(self.project_dir(), "task.approved"), 1)
        self.assert_ok(self.claim(task, lease=60), "claim_task")

    def test_open_task_budget_enforced(self):
        self.create_project()
        self.join_agent()
        config_path = self.home / "swarm.config.json"
        config = helpers.read_json_file(config_path) if config_path.is_file() else {"version": 1}
        config.setdefault("defaults", {})["max_open_tasks"] = 2
        helpers.write_json_file(config_path, config)

        self.create_task(title="Renew the TLS certificates", ready=True, type="operations",
                         required_capabilities=["operations"])
        self.create_task(title="Write the deployment runbook", ready=True, type="documentation",
                         required_capabilities=["documentation"])
        third = self.create_task(title="Migrate artifacts to object storage", ready=True,
                                 type="operations", required_capabilities=["operations"],
                                 expect_failure=True)
        self.assert_failure(third, code="BUDGET_EXCEEDED", exit_codes=(5,),
                            note="CONTRACT §7.4: open task count >= max_open_tasks -> exit 5 BUDGET_EXCEEDED")

    def test_create_force_bypasses_budget_gate(self):
        # CONTRACT §13 A1: --force bypasses the budget gate, still emits task.created with
        # details.forced=true plus a budget.warning event.
        self.create_project()
        self.join_agent()
        config_path = self.home / "swarm.config.json"
        config = helpers.read_json_file(config_path) if config_path.is_file() else {"version": 1}
        config.setdefault("defaults", {})["max_open_tasks"] = 1
        helpers.write_json_file(config_path, config)

        self.create_task(title="Seed the metrics dashboard", ready=True, type="operations",
                         required_capabilities=["operations"])
        draft = self.task_draft(title="Rotate the production secrets", type="operations",
                                required_capabilities=["operations"],
                                outputs=["artifacts/rotate-production-secrets.md"],
                                objective="Rotate every production secret and record the evidence.")
        draft_path = self.write_json(self.next_draft_path("forced"), draft)
        forced = self.cli("validate_task.py", "create", "--file", str(draft_path),
                          "--ready", "--force")
        body = self.assert_ok(forced, "validate_task")
        task_id = helpers.find_first_key(body, "task_id")
        self.assertIsNotNone(task_id)
        created = [event for event in helpers.read_events(self.project_dir())
                   if event.get("type") == "task.created" and event.get("task_id") == task_id]
        self.assertEqual(len(created), 1)
        self.assertIs((created[0].get("details") or {}).get("forced"), True,
                      msg="CONTRACT §13 A1: forced creation records event details.forced=true")
        self.assertGreaterEqual(helpers.count_events(self.project_dir(), "budget.warning"), 1,
                                msg="CONTRACT §13 A1: budget gate exceeded -> budget.warning event")

    def test_event_rate_limit(self):
        self.create_project()
        config_path = self.home / "swarm.config.json"
        config = helpers.read_json_file(config_path) if config_path.is_file() else {"version": 1}
        config.setdefault("defaults", {})["max_events_per_minute"] = 2
        helpers.write_json_file(config_path, config)

        rate_agent = "A-rate-01"  # fresh agent: its event window contains only the emits below
        for index in range(2):
            emitted = self.cli("publish_event.py", "emit", "--type", "task.progress",
                               "--summary", "progress %d" % index, agent=rate_agent)
            self.assert_ok(emitted, "publish_event")

        failure = None
        for index in range(5):
            emitted = self.cli("publish_event.py", "emit", "--type", "task.progress",
                               "--summary", "flood %d" % index, agent=rate_agent)
            if emitted.returncode != 0:
                failure = emitted
                break
        self.assertIsNotNone(failure,
                             msg="CONTRACT §6.4: more than max_events_per_minute events in 60s must be refused")
        self.assert_failure(failure, code="BUDGET_EXCEEDED", exit_codes=(5,),
                            note="CONTRACT §6.4: rate-limited emit -> exit 5 BUDGET_EXCEEDED")

        exempt = self.cli("publish_event.py", "emit", "--type", "error.reported",
                          "--summary", "always recorded even when rate limited", agent=rate_agent)
        self.assert_ok(exempt, "publish_event")
        self.assertGreaterEqual(helpers.count_events(self.project_dir(), "task.progress", rate_agent), 2)

    def test_heartbeat_is_suppressed_within_60s(self):
        self.create_project()
        self.join_agent()
        first = self.cli("publish_event.py", "heartbeat")
        self.assert_ok(first, "publish_event")
        self.assertEqual(helpers.count_events(self.project_dir(), "agent.heartbeat"), 1)
        second = self.cli("publish_event.py", "heartbeat")
        self.assert_ok(second, "publish_event")
        self.assertEqual(helpers.count_events(self.project_dir(), "agent.heartbeat"), 1,
                         msg="CONTRACT §6.4/§7.6: heartbeat is emitted at most once per 60s")


# ======================================================================================
# cross-cutting invariants: status machine, cycles, CAS, schema rejection, ids, events
# ======================================================================================

class InvariantsTests(SwarmCLITestCase):
    def seed(self):
        self.create_project()
        self.join_agent()

    def test_dependency_cycle_rejected(self):
        self.seed()
        first = self.create_task(title="Renew the TLS certificates", ready=True)
        second = self.create_task(title="Update the release runbook", dependencies=[first])
        patch_path = self.write_json(self.next_draft_path("patch"), {"dependencies": [second]})
        result = self.cli("validate_task.py", "update", "--task", first, "--file", str(patch_path),
                          "--expect-version", "1")
        # CONTRACT §5 names the cycle condition (DEP_CYCLE). The contract does not pin whether it
        # must be the top-level error.code or whether it is enough that the cycle is reported inside
        # a generic SEMANTIC_INVALID envelope. Accept either representation, but require the code.
        body = self.assert_failure(result, exit_codes=(2,),
                                   note="CONTRACT §5/§7.4: dependency graph must stay acyclic")
        error = body.get("error") or {}
        detail_text = (str(error.get("message") or "")
                       + json.dumps(error.get("details") or {}, ensure_ascii=False))
        self.assertTrue(error.get("code") == "DEP_CYCLE" or "DEP_CYCLE" in detail_text,
                        msg=result.describe("CONTRACT §5: a dependency cycle must surface the DEP_CYCLE code"))
        self.assertEqual(self.task_doc(first).get("dependencies"), [],
                         msg="a rejected cycle must not be persisted")

    def test_illegal_status_transition_rejected(self):
        self.seed()
        task = self.create_task(title="Illegal transitions")
        jump = self.cli("validate_task.py", "transition", "--task", task, "--to", "completed",
                        "--reason", "skip all the work")
        self.assert_failure(jump, exit_codes=(2,),
                            note="CONTRACT §5: proposed -> completed is not a legal transition")
        wrong = self.cli("validate_task.py", "transition", "--task", task, "--to", "in_progress",
                         "--reason", "claim-less start")
        self.assert_failure(wrong, exit_codes=(2,),
                            note="CONTRACT §5: proposed -> in_progress is not a legal transition")

    def test_schema_invalid_task_fixtures_rejected_by_cli(self):
        self.seed()
        # Draft normalization (CONTRACT §13 clarification) rewrites generated fields such as
        # status/task_id; content-level violations must still be rejected here. Status/id
        # pattern rejection of full documents is covered by test_unit.SchemaFixtureTests.
        fixtures = ("invalid/task_missing_required.json", "invalid/task_extra_property.json",
                    "invalid/task_bad_acceptance.json")
        helpers.require_fixtures(*fixtures)
        for fixture in fixtures:
            with self.subTest(fixture=fixture):
                result = self.cli("validate_task.py", "check", "--file",
                                  str(helpers.fixture_path(fixture)))
                self.assert_failure(result, exit_codes=(2,),
                                    note="CONTRACT §9/§11: invalid fixture %s must be rejected" % fixture)

    def test_unknown_event_type_rejected(self):
        self.seed()
        result = self.cli("publish_event.py", "emit", "--type", "task.magic",
                          "--summary", "not in the event enum")
        self.assert_failure(result, exit_codes=(2,),
                            note="CONTRACT §4.5: event type must be in the documented enum")

    def test_update_cas_version_conflict(self):
        self.seed()
        task = self.create_task(title="CAS protected task")
        patch_path = self.write_json(self.next_draft_path("patch"), {"priority": 60})
        result = self.cli("validate_task.py", "update", "--task", task, "--file", str(patch_path),
                          "--expect-version", "999")
        self.assert_failure(result, code="VERSION_CONFLICT", exit_codes=(3,),
                            note="CONTRACT §6.2/§7.4: stale --expect-version -> VERSION_CONFLICT")

    def test_event_log_append_only(self):
        self.seed()
        events_dir = self.project_dir() / "board" / "events"
        before = {}
        if events_dir.is_dir():
            for path in sorted(events_dir.glob("*.jsonl")):
                before[path.name] = path.read_text(encoding="utf-8")
        before_count = helpers.count_events(self.project_dir())

        emitted = self.cli("publish_event.py", "emit", "--type", "task.progress",
                           "--summary", "append-only probe")
        self.assert_ok(emitted, "publish_event")

        for name, text in before.items():
            current = (events_dir / name).read_text(encoding="utf-8")
            self.assertTrue(current.startswith(text),
                            msg="CONTRACT §2.2: event logs are append-only; %s changed earlier bytes" % name)
        after_count = helpers.count_events(self.project_dir())
        self.assertEqual(after_count, before_count + 1,
                         msg="CONTRACT §6.4: exactly one event line appended")
        newest = helpers.read_events(self.project_dir())[-1]
        self.assertRegex(newest.get("event_id", ""), helpers.EVENT_ID_RE)
        self.assertRegex(newest.get("ts", ""), helpers.TS_RE)
        self.assertEqual(newest.get("type"), "task.progress")

    def test_one_event_per_mutating_command(self):
        self.seed()
        task = self.create_task(title="Event accounting", ready=True)
        self.assertEqual(helpers.count_events(self.project_dir(), "task.created"), 1)
        self.claim_ok(task, lease=60)
        self.assertEqual(helpers.count_events(self.project_dir(), "task.claimed"), 1)
        released = self.release(task, "done with it for now")
        self.assert_ok(released, "claim_task")
        self.assertEqual(helpers.count_events(self.project_dir(), "task.released"), 1)

    def test_identifier_formats(self):
        self.seed()
        self.assertRegex(self.project, helpers.PROJECT_ID_RE)
        first = self.create_task(title="Generate API access tokens", ready=True)
        second = self.create_task(title="Archive historical deliveries")
        third = self.create_task(title="Audit the event log")
        self.assertEqual([first, second, third], ["T-001", "T-002", "T-003"])
        self.claim_ok(first, lease=60)
        claim = helpers.read_live_claim(self.home, self.project, first)
        self.assertRegex(claim.get("fencing_token", ""), helpers.FENCING_RE)
        self.assertIsInstance(claim.get("claim_seq"), int)
        self.assertEqual(claim.get("claim_seq"), 1)
        agent = helpers.read_json_file(self.project_dir() / "agents" / ("%s.json" % self.AGENT))
        self.assertRegex(agent.get("agent_id", ""), helpers.AGENT_ID_RE)
        for event in helpers.read_events(self.project_dir()):
            self.assertRegex(event.get("event_id", ""), helpers.EVENT_ID_RE)
            self.assertRegex(event.get("ts", ""), helpers.TS_RE)
            self.assertEqual(event.get("project_id"), self.project)


# ======================================================================================
# CONTRACT §13 A9 — lint additions (retry bounds, claim fencing, delivery stages, project enums)
# ======================================================================================

class LintInvariantTests(SwarmCLITestCase):
    def setUp(self):
        super().setUp()
        self.create_body = self.create_project()
        self.join_agent()

    def assert_lint_dirty(self, note):
        result = self.lint_result()
        self.assertEqual(result.returncode, 2, msg=result.describe(note))
        body = result.parse()
        self.assertIs(body.get("ok"), False,
                      msg=result.describe(note + ": exit 2 with --json must use the failure envelope (§7.1)"))
        errors = helpers.find_first_key(body, "errors")
        if errors is None:
            details = (body.get("error") or {}).get("details") or {}
            errors = helpers.find_first_key(details, "errors")
        self.assertTrue(errors, msg=result.describe(note + ": lint must report the errors it exited on"))

    def _task_file(self, task):
        return self.project_dir() / "board" / "tasks" / ("%s.json" % task)

    def test_lint_clean_with_scaffolded_templates_under_templates_dir(self):
        # CONTRACT §13 A11: record templates go to <project>/templates/, never into the live
        # decisions/ handoffs/ research/ record directories; lint ignores <project>/templates/**.
        project = self.project_dir()
        templates_dir = project / "templates"
        self.assertTrue(templates_dir.is_dir(),
                        msg="CONTRACT §13 A11: create must create <project>/templates/")

        sources = {
            "HANDOFF_TEMPLATE.json": helpers.SKILL_ROOT / "templates" / "project" / "handoffs" / "HANDOFF_TEMPLATE.json",
            "DECISION_TEMPLATE.json": helpers.SKILL_ROOT / "templates" / "project" / "decisions" / "DECISION_TEMPLATE.json",
            "RESEARCH_TEMPLATE.md": helpers.SKILL_ROOT / "templates" / "project" / "research" / "RESEARCH_TEMPLATE.md",
            "TASK_TEMPLATE.json": helpers.SKILL_ROOT / "templates" / "task" / "TASK_TEMPLATE.json",
            "DELIVERY_TEMPLATE.json": helpers.SKILL_ROOT / "templates" / "delivery" / "DELIVERY_TEMPLATE.json",
        }
        for name, source in sources.items():
            if not source.is_file():
                continue  # CONTRACT §10 fallback when a skill template is absent
            self.assertTrue((templates_dir / name).is_file(),
                            msg="CONTRACT §13 A11: %s must be scaffolded to <project>/templates/" % name)

        for live_dir in ("handoffs", "decisions", "research"):
            live_path = project / live_dir
            stray = sorted(p.name for p in live_path.glob("*TEMPLATE*")) if live_path.is_dir() else []
            self.assertEqual(stray, [],
                             msg="CONTRACT §13 A11: %s/ must contain no template files, found %r"
                                 % (live_dir, stray))

        scaffolded = helpers.find_first_key(self.create_body, "scaffolded")
        self.assertIsNotNone(scaffolded,
                             msg="CONTRACT §13 A11: create data must expose 'scaffolded' paths")
        paths = []
        for item in (scaffolded if isinstance(scaffolded, list) else [scaffolded]):
            if isinstance(item, str):
                paths.append(item.replace("\\", "/"))
            elif isinstance(item, dict):
                for key in ("path", "to", "destination"):
                    if isinstance(item.get(key), str):
                        paths.append(item[key].replace("\\", "/"))
                        break
        for name in sources:
            if not sources[name].is_file():
                continue
            expected = "templates/" + name
            self.assertIn(expected, paths,
                          msg="CONTRACT §13 A11: data.scaffolded must list %r, got %r" % (expected, paths))
        for legacy in ("handoffs/HANDOFF_TEMPLATE.json", "decisions/DECISION_TEMPLATE.json",
                       "research/RESEARCH_TEMPLATE.md"):
            self.assertNotIn(legacy, paths,
                             msg="CONTRACT §13 A11: legacy template path %r must not be scaffolded" % legacy)

        self.assert_lint_clean("CONTRACT §13 A11/§9: lint ignores <project>/templates/** and stays clean")

    def test_lint_flags_invalid_project_phase(self):
        project_path = self.project_dir() / "PROJECT.json"
        project = helpers.read_json_file(project_path)
        project["phase"] = "bogus"
        helpers.write_json_file(project_path, project)
        self.assert_lint_dirty("CONTRACT §13 A9: invalid PROJECT.json phase is a lint error")

    def test_lint_flags_claimed_task_without_live_claim(self):
        task = self.create_task(title="Orphan claim", ready=True)
        self.claim_ok(task, lease=120)
        claim_files = helpers.live_claim_files(self.home, self.project)
        self.assertEqual(len(claim_files), 1)
        claim_files[0].unlink()
        self.assert_lint_dirty("CONTRACT §13 A9: claimed task must have a live claim with matching fencing")

    def test_lint_flags_retry_out_of_bounds(self):
        task = self.create_task(title="Bad retry bounds")
        path = self._task_file(task)
        doc = helpers.read_json_file(path)
        doc["retry"] = {"count": 5, "max": 3}
        helpers.write_json_file(path, doc)
        self.assert_lint_dirty("CONTRACT §13 A9: retry.count <= retry.max")

    def test_lint_flags_review_and_completed_without_delivery(self):
        task = self.create_task(title="Fake review state")
        path = self._task_file(task)
        doc = helpers.read_json_file(path)
        doc["status"] = "review"
        doc["claim"] = None
        helpers.write_json_file(path, doc)
        self.assert_lint_dirty("CONTRACT §13 A9: review requires a submitted delivery")

        doc["status"] = "completed"
        doc["result"] = {"verified_by": "A-test-01", "delivery_id": "DL-999"}
        helpers.write_json_file(path, doc)
        self.assert_lint_dirty("CONTRACT §13 A9: completed requires a verified delivery")


# ======================================================================================
# pheromone: add / list / decay / prune (CONTRACT §8.3, §7.8, §13 A6)
# ======================================================================================

class PheromoneTests(SwarmCLITestCase):
    def setUp(self):
        super().setUp()
        self.create_project()
        self.join_agent()

    def _signal(self, signal_id, *, p0, lam, days_ago, kind="success_path", evidence=None):
        return {
            "signal_id": signal_id,
            "project_id": self.project,
            "kind": kind,
            "capability_tags": ["research"],
            "task_ids": [],
            "p0": p0,
            "lambda": lam,
            "created_at": helpers.ts_days_ago(days_ago),
            "updated_at": helpers.ts_days_ago(days_ago),
            "note": "hand-authored signal fixture",
            "evidence_refs": evidence or ["delivery/DL-001.json"],
            "agent_id": self.AGENT,
            "version": 1,
        }

    def test_pheromone_add_requires_evidence_and_records_signal(self):
        missing = self.cli("score_tasks.py", "pheromone", "add", "--kind", "success_path",
                           "--tags", "research", "--p0", "0.8", "--note", "no evidence supplied")
        self.assert_failure(missing, exit_codes=(2,),
                            note="CONTRACT §4.10: evidence_refs must be non-empty (evidence or it is not a signal)")

        added = self.cli("score_tasks.py", "pheromone", "add", "--kind", "success_path",
                         "--tags", "research,implementation", "--p0", "0.8", "--lambda", "0.01",
                         "--note", "documentation-first tasks verified cleanly", "--evidence",
                         "delivery/DL-001.json")
        body = self.assert_ok(added, "score_tasks")
        signal_id = helpers.find_first_key(body, "signal_id")
        self.assertIsNotNone(signal_id, msg=added.describe("CONTRACT §7.8: pheromone add allocates PH-###"))
        self.assertRegex(signal_id, helpers.SIGNAL_ID_RE)
        signal = helpers.read_json_file(self.project_dir() / "board" / "pheromone" / ("%s.json" % signal_id))
        self.assertEqual(signal.get("kind"), "success_path")
        self.assertAlmostEqual(float(signal.get("p0", 0)), 0.8, places=6)
        self.assertTrue(signal.get("evidence_refs"), msg="CONTRACT §4.10: evidence_refs is non-empty")
        self.assertEqual(helpers.count_events(self.project_dir(), "pheromone.adjusted"), 1)

    def test_decay_math_via_pheromone_list(self):
        helpers.write_json_file(self.project_dir() / "board" / "pheromone" / "PH-001.json",
                                self._signal("PH-001", p0=0.8, lam=0.01, days_ago=10))
        listed = self.cli("score_tasks.py", "pheromone", "list")
        body = self.assert_ok(listed, "score_tasks")

        record, strength_key = None, None
        for node in helpers.iter_dicts(body):
            if node.get("signal_id") == "PH-001":
                record = node
                for key, value in node.items():
                    if isinstance(value, (int, float)) and ("strength" in key.lower() or "decay" in key.lower()):
                        strength_key = key
                        break
                break
        self.assertIsNotNone(record, msg=listed.describe("CONTRACT §7.8: pheromone list includes the signal"))
        if strength_key is None:
            self.skipTest("blocked: pheromone list exposes no strength/decay field; CONTRACT §8.3 requires "
                          "'signals with current decayed strength' but does not pin the field name")
        expected = 0.8 * math.exp(-0.01 * 10.0)
        self.assertAlmostEqual(float(record[strength_key]), expected, delta=0.002,
                               msg="CONTRACT §8.3: strength = clamp(p0*exp(-lambda*age_days), 0, 1)")

    def test_prune_archives_old_weak_signals_only(self):
        pheromone_dir = self.project_dir() / "board" / "pheromone"
        helpers.write_json_file(pheromone_dir / "PH-001.json",
                                self._signal("PH-001", p0=0.5, lam=0.2, days_ago=100))
        helpers.write_json_file(pheromone_dir / "PH-002.json",
                                self._signal("PH-002", p0=1.0, lam=0.0, days_ago=1))
        helpers.write_json_file(pheromone_dir / "PH-003.json",
                                self._signal("PH-003", p0=1.0, lam=0.0, days_ago=100))
        pruned = self.cli("score_tasks.py", "pheromone", "prune")
        self.assert_ok(pruned, "score_tasks")
        archive = sorted((pheromone_dir / "archive").glob("PH-*.json"))
        self.assertEqual([path.name for path in archive], ["PH-001.json"],
                         msg="CONTRACT §13 A6: prune only when below threshold AND old enough")
        self.assertTrue((pheromone_dir / "PH-002.json").is_file(),
                        msg="a fresh strong signal must not be pruned")
        self.assertTrue((pheromone_dir / "PH-003.json").is_file(),
                        msg="CONTRACT §13 A6: an old but evidence-backed strong signal must never be pruned")


# ======================================================================================
# decision + handoff documents (CONTRACT §4.8 §4.9 §7.6)
# ======================================================================================

class DecisionHandoffTests(SwarmCLITestCase):
    def _handoff_draft(self, task_id, from_agent, fencing):
        # CONTRACT §13 clarification: handoff drafts may omit generated fields (handoff_id,
        # created_at, version); only author content + the live fencing token are supplied.
        return {
            "project_id": self.project,
            "task_id": task_id,
            "from_agent": from_agent,
            "to_agent": None,
            "completed_work": ["partial work recorded"],
            "artifact_paths": ["artifacts/report.md"],
            "verification": {"status": "partial", "notes": "still in progress"},
            "open_issues": [],
            "risks": [],
            "recommended_next_steps": ["continue from here"],
            "unverified_assumptions": [],
            "claim_fencing_token": fencing,
        }

    def test_handoff_sequence_scope(self):
        # CONTRACT §13 A7: handoff_seq is per task, handoff_id is project-wide.
        self.create_project()
        self.join_agent()
        self.join_agent(agent="A-test-02")
        first_task = self.create_task(title="Draft the recovery protocol", ready=True)
        second_task = self.create_task(title="Chart the pheromone decay curve", ready=True)
        self.claim_ok(first_task, lease=120)
        first_claim = helpers.read_live_claim(self.home, self.project, first_task)
        handoff_ids = []
        for _ in range(2):
            path = self.write_json(self.next_draft_path("handoff"),
                                   self._handoff_draft(first_task, self.AGENT,
                                                       first_claim["fencing_token"]))
            body = self.assert_ok(self.cli("publish_event.py", "handoff", "--file", str(path)),
                                  "publish_event")
            handoff_ids.append(helpers.find_first_key(body, "handoff_id"))
        self.claim_ok(second_task, lease=120, agent="A-test-02")
        second_claim = helpers.read_live_claim(self.home, self.project, second_task)
        path = self.write_json(self.next_draft_path("handoff"),
                               self._handoff_draft(second_task, "A-test-02",
                                                   second_claim["fencing_token"]))
        body = self.assert_ok(self.cli("publish_event.py", "handoff", "--file", str(path),
                                       agent="A-test-02"), "publish_event")
        handoff_ids.append(helpers.find_first_key(body, "handoff_id"))
        self.assertEqual(handoff_ids, ["H-001", "H-002", "H-003"],
                         msg="CONTRACT §13 A7: handoff_id is a project-wide monotonic counter")
        # filenames are <task_id>.<handoff_seq>.json; the contract does not pin zero padding,
        # so compare the integer sequences per task instead of literal filename strings.
        sequences = {}
        for path in (self.project_dir() / "handoffs").glob("T-*.json"):
            match = re.match(r"^(T-[0-9]{3,})\.([0-9]+)\.json$", path.name)
            self.assertIsNotNone(match, msg="CONTRACT §2.2: unexpected handoff filename %r" % path.name)
            sequences.setdefault(match.group(1), []).append(int(match.group(2)))
        self.assertEqual({key: sorted(value) for key, value in sequences.items()},
                         {first_task: [1, 2], second_task: [1]},
                         msg="CONTRACT §13 A7: handoff_seq is per task and restarts at 1 for each task")

    def test_decision_recorded(self):
        self.create_project()
        self.join_agent()
        # CONTRACT §13 clarification: decision drafts may omit generated timestamps
        # (proposed_at / decided_at); the engine normalizes them.
        draft = {
            "project_id": self.project,
            "title": "Use JSON for machine state",
            "status": "decided",
            "proposed_by": self.AGENT,
            "options": [
                {"option": "JSON", "pros": ["stdlib-parseable everywhere"], "cons": ["less pretty"],
                 "evidence": ["python stdlib json"]},
                {"option": "YAML", "pros": ["nicer"], "cons": ["third-party parser required"], "evidence": []},
            ],
            "decision": "JSON",
            "rationale": "Portability beats formatting.",
            "evidence": ["schemas/task.schema.json"],
            "dissent": [],
            "decided_by": self.AGENT,
            "affected_tasks": [],
        }
        draft_path = self.write_json(self.next_draft_path("decision"), draft)
        result = self.cli("publish_event.py", "decision", "--file", str(draft_path))
        body = self.assert_ok(result, "publish_event")
        decision_id = helpers.find_first_key(body, "decision_id")
        self.assertIsNotNone(decision_id, msg=result.describe("CONTRACT §7.6: decision allocates D-###"))
        self.assertRegex(decision_id, helpers.DECISION_ID_RE)
        decision = helpers.read_json_file(self.project_dir() / "decisions" / ("%s.json" % decision_id))
        self.assertEqual(decision.get("decision"), "JSON")
        self.assertEqual(helpers.count_events(self.project_dir(), "decision.recorded"), 1)

    def test_decision_and_handoff_drafts_with_bom_accepted(self):
        # CONTRACT §13 A12: publish_event --file (decision + handoff) must read UTF-8 with BOM.
        self.create_project()
        self.join_agent()
        task = self.create_task(title="BOM handoff task", ready=True)
        self.claim_ok(task, lease=120)
        claim = helpers.read_live_claim(self.home, self.project, task)

        decision_draft = {
            "project_id": self.project,
            "title": "BOM decision 🚀",
            "status": "decided",
            "proposed_by": self.AGENT,
            "options": [{"option": "BOM", "pros": ["notepad friendly"], "cons": [], "evidence": []}],
            "decision": "accept BOM input",
            "rationale": "Windows clients write BOMs.",
            "evidence": ["tests/fixtures"],
            "dissent": [],
            "decided_by": self.AGENT,
            "affected_tasks": [task],
        }
        decision_path = self.home / "bom-decision.json"
        decision_path.write_bytes(bom_json_bytes(decision_draft))
        decision_body = self.assert_ok(
            self.cli("publish_event.py", "decision", "--file", str(decision_path)), "publish_event")
        self.assertIsNotNone(helpers.find_first_key(decision_body, "decision_id"),
                             msg="CONTRACT §13 A12: BOM'd decision draft must be accepted")

        handoff_path = self.home / "bom-handoff.json"
        handoff_path.write_bytes(
            bom_json_bytes(self._handoff_draft(task, self.AGENT, claim["fencing_token"])))
        handoff_body = self.assert_ok(
            self.cli("publish_event.py", "handoff", "--file", str(handoff_path)), "publish_event")
        self.assertIsNotNone(helpers.find_first_key(handoff_body, "handoff_id"),
                             msg="CONTRACT §13 A12: BOM'd handoff draft must be accepted")


# ======================================================================================
# CONTRACT §13 A12 — BOM-tolerant reads and UTF-8-safe --json stdout
# ======================================================================================

class BomAndEncodingTests(SwarmCLITestCase):
    def test_goal_file_with_bom_and_non_gbk_content(self):
        goal = {
            "statement": "Ship the rocket \U0001F680 with \u4e2d\u6587 content.",
            "outcomes": ["rocket \U0001F680 launched"],
            "deliverables": ["artifacts/rocket.md"],
            "acceptance_criteria": ["goal file with BOM accepted"],
            "constraints": [],
            "risks": [],
        }
        path = self.home / "bom-goal.json"
        path.write_bytes(bom_json_bytes(goal))
        result = self.cli("discover_project.py", "create", "--name", "BOM Emoji Goal",
                          "--goal-file", str(path), project=False)
        body = self.assert_ok(result, "discover_project")
        project_id = helpers.find_first_key(body, "project_id")
        project = helpers.read_project(self.home, project_id)
        self.assertEqual((project.get("goal") or {}).get("statement"), goal["statement"],
                         msg="CONTRACT §13 A12: BOM'd --goal-file must be read with utf-8-sig")

    def test_task_draft_with_bom(self):
        self.create_project()
        self.join_agent()
        draft = self.task_draft(title="BOM task \U0001F680",
                                objective="Handle \u4e2d\u6587 and \U0001F680 safely.")
        path = self.home / "bom-task.json"
        path.write_bytes(bom_json_bytes(draft))
        result = self.cli("validate_task.py", "create", "--file", str(path))
        body = self.assert_ok(result, "validate_task")
        task_id = helpers.find_first_key(body, "task_id")
        doc = self.task_doc(task_id)
        self.assertEqual(doc.get("title"), draft["title"])
        self.assertEqual(doc.get("objective"), draft["objective"])

    def test_details_file_with_bom(self):
        self.create_project()
        self.join_agent()
        details = {"note": "details with \U0001F680 and \u4e2d\u6587", "level": 1}
        path = self.home / "bom-details.json"
        path.write_bytes(bom_json_bytes(details))
        result = self.cli("publish_event.py", "emit", "--type", "task.progress",
                          "--summary", "bom details probe", "--details", "@" + str(path))
        self.assert_ok(result, "publish_event")
        event = next(e for e in helpers.read_events(self.project_dir())
                     if e.get("type") == "task.progress" and e.get("summary") == "bom details probe")
        self.assertEqual((event.get("details") or {}).get("note"), details["note"],
                         msg="CONTRACT §13 A12: @file --details must be read with utf-8-sig")

    def test_user_config_with_bom(self):
        fake_home = self.home / "fake-user-home"
        fake_home.mkdir()
        configured_home = self.home / "configured-swarm-home"
        configured_home.mkdir()
        (fake_home / ".agent-swarm.json").write_bytes(bom_json_bytes({"home": str(configured_home)}))
        result = self.cli("swarm.py", "home", project=False, home=False,
                          env={"HOME": str(fake_home), "USERPROFILE": str(fake_home)})
        body = self.assert_ok(result, "swarm")
        resolved = helpers.find_first_key(body, "home")
        self.assertIsNotNone(resolved)
        self.assertEqual(Path(str(resolved)).resolve(), configured_home.resolve(),
                         msg="CONTRACT §13 A12: ~/.agent-swarm.json must be read with utf-8-sig")
        self.assertEqual(helpers.find_first_key(body, "home_source"), "config",
                         msg="CONTRACT §13 A14: ~/.agent-swarm.json must report home_source 'config'")

    def test_json_stdout_is_utf8_under_gbk_console(self):
        self.create_project(name="Console Encoding Project",
                            goal="Emoji console test \U0001F680 \u4e2d\u6587")
        hostile = {"PYTHONIOENCODING": "gbk", "PYTHONUTF8": "0"}
        checks = (
            ("swarm.py", ("version",), False),
            ("discover_project.py", ("list",), False),
            ("discover_project.py", ("show",), True),
        )
        for script, args, needs_project in checks:
            with self.subTest(script=script, args=args):
                result = self.cli(script, *args,
                                  project=(self.project if needs_project else False), env=hostile)
                self.assert_ok(result, script.replace(".py", ""))
                body, _text = self.assert_stdout_utf8(
                    result, note="A12: %s %s under PYTHONIOENCODING=gbk" % (script, " ".join(args)))
                self.assertIsInstance(body, dict)
        show = self.cli("discover_project.py", "show", env=hostile)
        self.assert_ok(show, "discover_project")
        _body, show_text = self.assert_stdout_utf8(show, note="A12: show under PYTHONIOENCODING=gbk")
        self.assertIn("\U0001F680", show_text,
                      msg="CONTRACT §13 A12/§0.3: non-GBK characters must survive --json output")


# ======================================================================================
# CONTRACT §13 A13 — event/claim client falls back to the agent registry
# ======================================================================================

class ClientFallbackTests(SwarmCLITestCase):
    def setUp(self):
        super().setUp()
        self.create_project()
        self.join_agent(client="dsh")
        self.task = self.create_task(title="Client resolution task", ready=True)

    def _event(self, event_type, summary=None):
        matches = [e for e in helpers.read_events(self.project_dir())
                   if e.get("type") == event_type and (summary is None or e.get("summary") == summary)]
        return matches[-1] if matches else None

    def test_registry_client_used_for_events_and_claims(self):
        created = self._event("task.created")
        self.assertIsNotNone(created, msg="task.created event missing")
        self.assertEqual(created.get("client"), "dsh",
                         msg="CONTRACT §13 A13: task.created uses the registry client 'dsh'")
        self.assert_ok(self.claim(self.task, lease=60), "claim_task")
        claim = helpers.read_live_claim(self.home, self.project, self.task)
        self.assertEqual(claim.get("client"), "dsh",
                         msg="CONTRACT §13 A13: claim record uses the registry client")
        claimed = self._event("task.claimed")
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed.get("client"), "dsh")

    def test_client_flag_and_env_precedence(self):
        self.assert_ok(self.cli("publish_event.py", "emit", "--type", "task.progress",
                                "--summary", "client env probe",
                                env={"AGENT_SWARM_CLIENT": "zcode"}), "publish_event")
        self.assertEqual(self._event("task.progress", "client env probe").get("client"), "zcode",
                         msg="CONTRACT §13 A13: AGENT_SWARM_CLIENT beats the registry")

        self.assert_ok(self.cli("publish_event.py", "emit", "--type", "task.progress",
                                "--summary", "client flag probe", client="codex",
                                env={"AGENT_SWARM_CLIENT": "zcode"}), "publish_event")
        self.assertEqual(self._event("task.progress", "client flag probe").get("client"), "codex",
                         msg="CONTRACT §13 A13: --client beats AGENT_SWARM_CLIENT")

        self.assert_ok(self.cli("publish_event.py", "emit", "--type", "task.progress",
                                "--summary", "client registry probe"), "publish_event")
        self.assertEqual(self._event("task.progress", "client registry probe").get("client"), "dsh",
                         msg="CONTRACT §13 A13: registry client precedes the 'other' fallback")


# ======================================================================================
# CONTRACT §13 A15 — one-command `/agent-swarm <goal>` entry convergence
# ======================================================================================

class A15EntryTests(SwarmCLITestCase):
    GOAL = "Unify the swarm entry UX so identical goal text from every client converges to one project."
    CAPS = "implementation,testing,verification"

    def setUp(self):
        super().setUp()
        helpers.require_subcommand("discover_project.py", "enter")

    # -- helpers -----------------------------------------------------------------------
    def enter(self, *args, agent=None, client=None, script="discover_project.py"):
        return self.cli(script, "enter", *args, project=False, agent=agent, client=client)

    def enter_ok(self, *args, agent=None, client=None, script="discover_project.py"):
        result = self.enter(*args, agent=agent, client=client, script=script)
        expected = "discover_project" if script.startswith("discover") else "swarm"
        return self.assert_ok(result, expected), result

    def _project_dir_of(self, project_id):
        return helpers.project_dir(self.home, project_id)

    def _enter_created(self, goal=None, agent="A-dsh-t1", client="dsh", capabilities=None):
        body, _ = self.enter_ok("--goal-text", goal or self.GOAL,
                                "--capabilities", capabilities or self.CAPS,
                                agent=agent, client=client)
        self.project = helpers.find_first_key(body, "project_id")
        return body

    def _task(self, task_id):
        return helpers.read_task(self.home, self.project, task_id)

    # -- 1. two clients, identical goal text -------------------------------------------
    def test_two_clients_identical_goal_converge(self):
        body1 = self._enter_created(agent="A-dsh-t1", client="dsh")
        project_id = helpers.find_first_key(body1, "project_id")
        self.assertRegex(project_id, helpers.GOAL_PROJECT_ID_RE)
        self.assertEqual(helpers.find_first_key(body1, "action"), "created")
        self.assertIs(helpers.find_first_key(body1, "needs_plan"), True)
        goal_key = helpers.find_first_key(body1, "goal_key")
        self.assertRegex(goal_key, helpers.GOAL_KEY_RE)

        body2, _ = self.enter_ok("--goal-text", self.GOAL, "--capabilities", self.CAPS,
                                 agent="A-claude-t1", client="claude-code")
        self.assertEqual(helpers.find_first_key(body2, "project_id"), project_id,
                         msg="CONTRACT §13 A15: identical goal text must converge on one project")
        self.assertEqual(helpers.find_first_key(body2, "action"), "joined")
        # CONTRACT §13 A17.3 supersedes A15.2's "every entrant plans": on an empty project only
        # the planning-lease holder plans; the second client waits with wait_status="planning".
        self.assertIs(helpers.find_first_key(body2, "needs_plan"), False,
                      msg="CONTRACT §13 A17.3: only the planning-lease holder plans")
        self.assertEqual(helpers.find_first_key(body2, "wait_status"), "planning")
        planning = helpers.find_first_key(body2, "planning") or {}
        self.assertIs(planning.get("owner"), False)
        self.assertEqual(planning.get("holder"), "A-dsh-t1")
        self.assertEqual(helpers.find_first_key(body2, "goal_key"), goal_key)

        project_dirs = sorted(p for p in (self.home / "projects").glob("P-*") if p.is_dir())
        self.assertEqual(len(project_dirs), 1, msg="CONTRACT §13 A15: exactly one project directory")
        pdir = self._project_dir_of(project_id)
        self.assertEqual(helpers.read_json_file(pdir / "agents" / "A-dsh-t1.json").get("client"), "dsh")
        self.assertEqual(helpers.read_json_file(pdir / "agents" / "A-claude-t1.json").get("client"),
                         "claude-code")
        self.assertEqual(helpers.count_events(pdir, "project.created"), 1)
        self.assertEqual(helpers.count_events(pdir, "agent.joined"), 2)

    # -- 2. normalization determinism ---------------------------------------------------
    def test_goal_normalization_determinism(self):
        variants = (
            ("A-dsh-t1", "dsh", "converge the swarm entry flow"),
            ("A-claude-t1", "claude-code", "  Converge   the Swarm   Entry FLOW.  "),
            ("A-qwen-t1", "qwen", "Ｃｏｎｖｅｒｇｅ ｔｈｅ "
                                  "ｓｗａｒｍ ｅｎｔｒｙ "
                                  "ｆｌｏｗ。"),
            ("A-codex-t1", "codex", "converge\tthe swarm\r\nentry flow"),
        )
        project_ids = []
        for agent, client, text in variants:
            body, _ = self.enter_ok("--goal-text", text.replace("\\t", "\t").replace("\\r", "\r")
                                    .replace("\\n", "\n"),
                                    "--capabilities", self.CAPS, agent=agent, client=client)
            project_ids.append(helpers.find_first_key(body, "project_id"))
        self.assertTrue(all(pid == project_ids[0] for pid in project_ids),
                        msg="CONTRACT §13 A15.1: whitespace/case/NFKC/trailing-punctuation "
                            "variants must normalize to one project, got %r" % (project_ids,))
        self.assertRegex(project_ids[0], helpers.GOAL_PROJECT_ID_RE)

        different, _ = self.enter_ok("--goal-text", "A genuinely different goal about database migrations.",
                                     "--capabilities", self.CAPS, agent="A-dsh-t2", client="dsh")
        different_id = helpers.find_first_key(different, "project_id")
        self.assertNotEqual(different_id, project_ids[0],
                            msg="CONTRACT §13 A15.1: materially different goal text is a new project")
        self.assertRegex(different_id, helpers.GOAL_PROJECT_ID_RE)

    # -- 3. re-entry idempotency -------------------------------------------------------
    def test_reentry_idempotent_heartbeat(self):
        body = self._enter_created(agent="A-dsh-t1", client="dsh")
        project_id = helpers.find_first_key(body, "project_id")
        pdir = self._project_dir_of(project_id)
        project_before = helpers.read_project(self.home, project_id)

        for _ in range(2):
            again, _ = self.enter_ok("--goal-text", self.GOAL, "--capabilities", self.CAPS,
                                     agent="A-dsh-t1", client="dsh")
            self.assertEqual(helpers.find_first_key(again, "action"), "joined")
            self.assertEqual(helpers.find_first_key(again, "project_id"), project_id)

        alias, _ = self.enter_ok("--goal-text", self.GOAL, "--capabilities", self.CAPS,
                                 agent="A-dsh-t1", client="dsh", script="swarm.py")
        self.assertEqual(helpers.find_first_key(alias, "action"), "joined",
                         msg="CONTRACT §13 A15.2: swarm.py enter is a thin alias")
        self.assertEqual(helpers.find_first_key(alias, "project_id"), project_id)

        self.assertEqual(helpers.count_events(pdir, "agent.joined"), 1,
                         msg="CONTRACT §13 A15.2: re-entry emits no duplicate agent.joined")
        self.assertGreaterEqual(helpers.count_events(pdir, "agent.heartbeat"), 1,
                                msg="CONTRACT §13 A15.2: re-entry emits an agent.heartbeat")
        self.assertEqual(helpers.count_events(pdir, "project.created"), 1)
        project_after = helpers.read_project(self.home, project_id)
        self.assertEqual(project_after.get("version"), project_before.get("version"),
                         msg="CONTRACT §13 A15.2: re-entry never rewrites an existing project")
        self.assertEqual(project_after.get("goal_key"), project_before.get("goal_key"))
        self.assertEqual(sorted((pdir / "board" / "tasks").glob("*.json")), [],
                         msg="re-entry must not create tasks")
        self.assertEqual(helpers.live_claim_files(self.home, project_id), [],
                         msg="re-entry must not create claims")

    # -- 4. needs_plan=false: candidates, board, concurrent --claim ----------------------
    def test_needs_plan_false_candidates_board_and_claim_race(self):
        self._enter_created(agent="A-dsh-t1", client="dsh")
        project_id = self.project
        pdir = self._project_dir_of(project_id)
        high = self.create_task(title="Implement the entry parser", priority=90, ready=True,
                                required_capabilities=["implementation"], agent="A-dsh-t1")
        self.create_task(title="Write the entry regression suite", priority=50, ready=True,
                         required_capabilities=["testing"], agent="A-dsh-t1")
        self.create_task(title="Document the entry flow", priority=30, ready=True,
                         required_capabilities=["documentation"], agent="A-dsh-t1")

        body, _ = self.enter_ok("--goal-text", self.GOAL, "--capabilities", self.CAPS,
                                agent="A-dsh-t1", client="dsh")
        self.assertEqual(helpers.find_first_key(body, "action"), "joined")
        self.assertIs(helpers.find_first_key(body, "needs_plan"), False,
                      msg="CONTRACT §13 A15.2: needs_plan=false once tasks exist")
        candidates = helpers.find_first_key(body, "candidates") or []
        self.assertEqual(len(candidates), 3, msg="CONTRACT §13 A15.2: candidates are claimable tasks")
        scores = []
        for candidate in candidates:
            score = None
            for key in ("final", "score"):
                if isinstance(candidate.get(key), (int, float)):
                    score = float(candidate[key])
                    break
            self.assertIsNotNone(score, msg="candidate row needs a numeric final/score: %r" % (candidate,))
            scores.append(score)
        self.assertEqual(scores, sorted(scores, reverse=True),
                         msg="CONTRACT §13 A15.2: candidates are ordered by score")
        self.assertEqual(helpers.task_id_of(candidates[0]), high,
                         msg="CONTRACT §13 A15.2: highest-scored (priority 90) task ranks first")
        board = helpers.find_first_key(body, "board") or {}
        self.assertEqual(board.get("tasks"), 3)
        self.assertEqual(board.get("live_claims"), 0)
        self.assertEqual((board.get("by_status") or {}).get("ready"), 3)

        proc_one, argv_one = self.popen("discover_project.py", "enter", "--goal-text", self.GOAL,
                                        "--capabilities", self.CAPS, "--claim",
                                        agent="A-dsh-t1", client="dsh")
        proc_two, argv_two = self.popen("discover_project.py", "enter", "--goal-text", self.GOAL,
                                        "--capabilities", self.CAPS, "--claim",
                                        agent="A-claude-t1", client="claude-code")
        results = [self.finish(proc_one, argv_one), self.finish(proc_two, argv_two)]
        for result in results:
            self.assert_ok(result, "discover_project")
        successes = []
        for result in results:
            payload = result.parse()
            claimed = helpers.find_first_key(payload, "claimed")
            errors = helpers.find_first_key(payload, "claim_errors") or []
            if claimed:
                successes.append(claimed)
            elif errors:
                codes = {entry.get("code") for entry in errors if isinstance(entry, dict)}
                self.assertIn("CLAIM_TAKEN", codes,
                              msg="CONTRACT §13 A15.2: a failed --claim reports CLAIM_TAKEN, got %r"
                                  % (errors,))
        self.assertTrue(successes, msg="CONTRACT §13 A15.2: at least one concurrent --claim must succeed")
        claimed_ids = [helpers.task_id_of(claim) for claim in successes]
        self.assertEqual(len(claimed_ids), len(set(claimed_ids)),
                         msg="CONTRACT §13 A15.2: two clients must never claim the same task: %r"
                             % (claimed_ids,))
        live_files = helpers.live_claim_files(self.home, project_id)
        self.assertEqual(len(live_files), len(successes),
                         msg="CONTRACT §13 A15.2: exactly one live claim file per successful claim")
        for task_id in claimed_ids:
            self.assertEqual(self._task(task_id).get("status"), "claimed")
        del pdir

    # -- 5. --claim requires non-empty capabilities -------------------------------------
    def test_enter_claim_requires_capabilities(self):
        no_flag = self.enter("--goal-text", self.GOAL + " caps omitted", "--claim",
                             agent="A-dsh-t1", client="dsh")
        self.assert_failure(no_flag, exit_codes=(2,),
                            note="CONTRACT §13 A15.2: --claim requires a non-empty --capabilities")
        empty_flag = self.enter("--goal-text", self.GOAL + " empty caps", "--claim",
                                "--capabilities", "", agent="A-dsh-t1", client="dsh")
        self.assert_failure(empty_flag, exit_codes=(2,),
                            note="CONTRACT §13 A15.2: empty --capabilities with --claim is invalid args")

    # -- 6. update --goal-file ----------------------------------------------------------
    def test_update_goal_file_semantics(self):
        helpers.require_subcommand_flag("discover_project.py", "update", "--goal-file")
        self._enter_created(agent="A-dsh-t1", client="dsh")
        project_id = self.project
        pdir = self._project_dir_of(project_id)
        project = helpers.read_project(self.home, project_id)
        goal_key = project.get("goal_key")
        self.assertRegex(goal_key, helpers.GOAL_KEY_RE)

        refined = {
            "statement": "Unify the swarm entry UX so identical goal text from every client converges to one project.",
            "outcomes": ["one project per identical goal text"],
            "deliverables": ["scripts/discover_project.py enter"],
            "acceptance_criteria": ["two clients converge on one project", "re-entry is idempotent"],
            "constraints": ["never derive identity from client, session, host or cwd"],
            "risks": ["goal normalization drift"],
        }
        goal_path = self.write_json(self.next_draft_path("goal"), refined)
        update = self.cli("discover_project.py", "update", "--goal-file", str(goal_path),
                          "--expect-version", str(project.get("version")),
                          "--reason", "first planner refined the raw goal")
        self.assert_ok(update, "discover_project")

        updated = helpers.read_project(self.home, project_id)
        self.assertEqual(updated.get("version"), int(project.get("version")) + 1,
                         msg="CONTRACT §13 A15.3: --goal-file bumps PROJECT.json version")
        self.assertEqual(updated.get("goal_key"), goal_key,
                         msg="CONTRACT §13 A15.3: --goal-file preserves goal_key")
        self.assertEqual((updated.get("goal") or {}).get("acceptance_criteria"),
                         refined["acceptance_criteria"])
        updated_events = [event for event in helpers.read_events(pdir)
                          if event.get("type") == "project.updated"]
        self.assertTrue(updated_events, msg="CONTRACT §13 A15.3: update emits project.updated")
        self.assertEqual((updated_events[-1].get("details") or {}).get("changed"), ["goal"],
                         msg="CONTRACT §13 A15.3: details.changed == [\"goal\"]")

        shown = self.cli("discover_project.py", "show")
        show_body = self.assert_ok(shown, "discover_project")
        dumped = json.dumps(show_body, ensure_ascii=False)
        for criterion in refined["acceptance_criteria"]:
            self.assertIn(criterion, dumped,
                          msg="CONTRACT §13 A15.3: new acceptance criteria visible via show")

        stale = self.cli("discover_project.py", "update", "--goal-file", str(goal_path),
                         "--expect-version", str(project.get("version")),
                         "--reason", "stale planner view")
        self.assert_failure(stale, code="VERSION_CONFLICT", exit_codes=(3,),
                            note="CONTRACT §13 A15.3: stale --expect-version -> exit 3")

    # -- 7. concurrent enter ------------------------------------------------------------
    def test_concurrent_enter_one_project(self):
        goal = "Concurrent entry must create exactly one shared project for identical goal text."
        proc_one, argv_one = self.popen("discover_project.py", "enter", "--goal-text", goal,
                                        "--capabilities", self.CAPS, agent="A-dsh-t1", client="dsh")
        proc_two, argv_two = self.popen("discover_project.py", "enter", "--goal-text", goal,
                                        "--capabilities", self.CAPS,
                                        agent="A-claude-t1", client="claude-code")
        results = [self.finish(proc_one, argv_one), self.finish(proc_two, argv_two)]
        for result in results:
            self.assert_ok(result, "discover_project")
        payloads = [result.parse() for result in results]
        project_ids = {helpers.find_first_key(payload, "project_id") for payload in payloads}
        self.assertEqual(len(project_ids), 1,
                         msg="CONTRACT §13 A15.2: concurrent identical-goal entries converge: %r"
                             % (project_ids,))
        actions = [helpers.find_first_key(payload, "action") for payload in payloads]
        self.assertEqual(sorted(actions), ["created", "joined"],
                         msg="CONTRACT §13 A15.2: mkdir-race loser re-reads and joins, got %r"
                             % (actions,))
        project_id = next(iter(project_ids))
        project_dirs = sorted(p for p in (self.home / "projects").glob("P-*") if p.is_dir())
        self.assertEqual(len(project_dirs), 1)
        pdir = self._project_dir_of(project_id)
        for agent in ("A-dsh-t1", "A-claude-t1"):
            self.assertTrue((pdir / "agents" / (agent + ".json")).is_file(),
                            msg="CONTRACT §13 A15.2: both concurrent entrants are registered")
        self.assertEqual(helpers.count_events(pdir, "project.created"), 1)


# ======================================================================================
# CONTRACT §13 A16 — shared-drive cross-machine semantics: staggered entry, follow/wait,
# takeover_ready, random pickup, verify-share, shared-home verification
# ======================================================================================

class A16Tests(SwarmCLITestCase):
    GOAL = "A16 shared-drive swarm: staggered entry, follow, random pickup and cross-machine verification."
    CAPS = "research,implementation,testing,verification,documentation"

    def setUp(self):
        super().setUp()
        helpers.require_subcommand("discover_project.py", "enter")

    # -- helpers -----------------------------------------------------------------------
    def enter(self, *args, agent=None, client=None, home=None):
        return self.cli("discover_project.py", "enter", *args, project=False, agent=agent,
                        client=client, home=home)

    def enter_ok(self, *args, agent=None, client=None, home=None):
        return self.assert_ok(self.enter(*args, agent=agent, client=client, home=home),
                              "discover_project")

    def _created(self, agent="A-a16-owner", client="dsh", caps=None, extra=()):
        body = self.enter_ok("--goal-text", self.GOAL, "--capabilities", caps or self.CAPS,
                             *extra, agent=agent, client=client)
        self.project = helpers.find_first_key(body, "project_id")
        return body

    def _project_id(self):
        self.assertIsNotNone(self.project, msg="test bug: no project created")
        return self.project

    def _pdir(self):
        return helpers.project_dir(self.home, self._project_id())

    def _clone_home(self, label):
        clone = self.home / ("clone-" + label)
        if clone.exists():
            shutil.rmtree(str(clone), ignore_errors=True)
        (clone / "projects").mkdir(parents=True)
        shutil.copytree(str(helpers.project_dir(self.home, self._project_id())),
                        str(clone / "projects" / self._project_id()))
        self.addCleanup(shutil.rmtree, str(clone), True)
        return clone

    def _pick_fields(self, body):
        pick = helpers.find_first_key(body, "pick")
        self.assertIsInstance(
            pick, dict,
            msg="CONTRACT §13 A16.3: --pick response must include a pick object, got %r" % (pick,))
        return pick

    # -- 1. staggered (asynchronous) entry ---------------------------------------------
    def test_staggered_entry_late_client_joins_without_reset(self):
        self._created(agent="A-dsh-a", client="dsh")
        project_id = self._project_id()
        pdir = self._pdir()
        project_before = helpers.read_project(self.home, project_id)
        tasks = [
            self.create_task(title="Shared-drive task alpha", type="implementation",
                             required_capabilities=["implementation"], priority=90,
                             ready=True, agent="A-dsh-a"),
            self.create_task(title="Shared-drive task beta", type="testing",
                             required_capabilities=["testing"], priority=60,
                             ready=True, agent="A-dsh-a"),
            self.create_task(title="Shared-drive task gamma", type="documentation",
                             required_capabilities=["documentation"], priority=30,
                             ready=True, agent="A-dsh-a"),
        ]
        self.claim_ok(tasks[0], lease=300, agent="A-dsh-a")

        body_b = self.enter_ok("--goal-text", self.GOAL, "--capabilities", self.CAPS,
                               agent="A-claude-b", client="claude-code")
        self.assertEqual(helpers.find_first_key(body_b, "action"), "joined")
        self.assertIs(helpers.find_first_key(body_b, "needs_plan"), False,
                      msg="CONTRACT §13 A16.2: a late entrant must not re-plan")
        board = helpers.find_first_key(body_b, "board") or {}
        self.assertEqual(board.get("live_claims"), 1,
                         msg="CONTRACT §13 A16.2: late entrant sees client A's live claim")
        peers = helpers.find_first_key(body_b, "peers") or []
        a_peer = next((peer for peer in peers if peer.get("agent_id") == "A-dsh-a"), None)
        self.assertIsNotNone(a_peer, msg="CONTRACT §13 A16.2: late entrant sees client A as a peer")
        self.assertIn(tasks[0], a_peer.get("current_tasks") or [],
                      msg="CONTRACT §13 A16.2: peer row shows A's claimed task")

        project_after = helpers.read_project(self.home, project_id)
        self.assertEqual(project_after.get("version"), project_before.get("version"),
                         msg="CONTRACT §13 A16.2: late entry must not reset PROJECT.json")
        self.assertEqual(project_after.get("created_at"), project_before.get("created_at"))

        claim_body = self.enter_ok("--goal-text", self.GOAL, "--capabilities", self.CAPS,
                                   "--claim", agent="A-claude-b", client="claude-code")
        claimed = helpers.find_first_key(claim_body, "claimed")
        claimed_task = helpers.task_id_of(claimed) if claimed else None
        self.assertIsNotNone(claimed_task, msg="CONTRACT §13 A16.2: late entrant claims a task")
        self.assertNotEqual(claimed_task, tasks[0],
                            msg="CONTRACT §13 A16.2: late entrant must not claim A's task")
        self.assertIn(claimed_task, tasks[1:])
        self.assertEqual(helpers.count_events(pdir, "task.created"), 3,
                         msg="CONTRACT §13 A16.2: late entry must not duplicate/re-plan tasks")
        self.assertEqual(len(helpers.live_claim_files(self.home, project_id)), 2)

    # -- 2. follow / wait ---------------------------------------------------------------
    def test_follow_timeout_and_claim_when_task_appears(self):
        helpers.require_subcommand_flag("discover_project.py", "enter", "--follow")
        helpers.require_subcommand_flag("discover_project.py", "enter", "--poll-interval")
        self._created(agent="A-owner", client="dsh", extra=("--max-concurrency", "5"))
        project_id = self._project_id()
        tasks = [self.create_task(title="Follow task %d" % index, type="implementation",
                                  required_capabilities=["implementation"],
                                  priority=90 - index * 10, ready=True, agent="A-owner")
                 for index in range(3)]
        for task in tasks:
            self.claim_ok(task, lease=300, agent="A-owner")

        timeout_body = self.enter_ok("--goal-text", self.GOAL, "--capabilities", self.CAPS,
                                     "--follow", "3", "--poll-interval", "1", "--claim",
                                     agent="A-wait-timeout", client="qwen")
        wait_status = helpers.find_first_key(timeout_body, "wait_status")
        self.assertIn(wait_status, ("timeout", "all_claimed"),
                      msg="CONTRACT §13 A16.2: an all-claimed board reports "
                          "wait_status timeout|all_claimed after --follow expires; got %r"
                          % (wait_status,))
        waited = helpers.find_first_key(timeout_body, "waited_seconds")
        self.assertIsInstance(waited, (int, float))
        self.assertGreaterEqual(float(waited), 3.0,
                                msg="CONTRACT §13 A16.2: enter --follow 3 waits at least 3 seconds")
        self.assertGreaterEqual(int(helpers.find_first_key(timeout_body, "poll_cycles") or 0), 1)
        self.assertIsNone(helpers.find_first_key(timeout_body, "claimed"))
        self.assertLessEqual(
            helpers.count_events(self._pdir(), "agent.heartbeat", "A-wait-timeout"), 1,
            msg="CONTRACT §13 A16.2: follow heartbeats are rate-limited to <=1 per 60s")

        proc, argv = self.popen("discover_project.py", "enter", "--goal-text", self.GOAL,
                                "--capabilities", self.CAPS, "--follow", "6",
                                "--poll-interval", "1", "--claim",
                                agent="A-wait-claim", client="zcode")
        time.sleep(1.8)
        released = self.release(tasks[0], "released so a waiting follower can pick it up",
                                agent="A-owner")
        self.assert_ok(released, "claim_task")
        result = self.finish(proc, argv)
        claim_body = self.assert_ok(result, "discover_project")
        self.assertEqual(helpers.find_first_key(claim_body, "wait_status"), "claimed",
                         msg="CONTRACT §13 A16.2: a task appearing during --follow is claimed")
        claimed = helpers.find_first_key(claim_body, "claimed")
        self.assertEqual(helpers.task_id_of(claimed), tasks[0])
        live = helpers.read_live_claim(self.home, project_id, tasks[0])
        self.assertEqual(live.get("agent_id"), "A-wait-claim")
        self.assertLessEqual(
            helpers.count_events(self._pdir(), "agent.heartbeat", "A-wait-claim"), 1,
            msg="CONTRACT §13 A16.2: wait heartbeats are rate-limited to <=1 per 60s")

    # -- 3. takeover_ready reported, never auto-taken -----------------------------------
    def test_takeover_ready_reported_without_auto_takeover(self):
        helpers.require_subcommand_flag("discover_project.py", "enter", "--follow")
        self._created(agent="A-owner", client="dsh")
        project_id = self._project_id()
        task = self.create_task(title="Expired lease takeover candidate", type="implementation",
                                required_capabilities=["implementation"], ready=True,
                                agent="A-owner")
        self.claim_ok(task, lease=1, agent="A-owner")
        expired_claim = helpers.read_live_claim(self.home, project_id, task)
        time.sleep(2.5)

        body = self.enter_ok("--goal-text", self.GOAL, "--capabilities", self.CAPS,
                             "--follow", "2", "--poll-interval", "1",
                             agent="A-claude-takeover", client="claude-code")
        takeover = helpers.find_first_key(body, "takeover_ready") or []
        ids = [helpers.task_id_of(item) for item in takeover]
        self.assertIn(task, ids,
                      msg="CONTRACT §13 A16.2: expired-lease claims are reported in takeover_ready")
        live = helpers.read_live_claim(self.home, project_id, task)
        self.assertEqual(live.get("fencing_token"), expired_claim.get("fencing_token"),
                         msg="CONTRACT §13 A16.2: enter never auto-takes-over")
        self.assertEqual(self.task_doc(task).get("status"), "claimed")

    # -- 4a. random pickup --------------------------------------------------------------
    def test_random_pickup_seeded_within_top_k(self):
        helpers.require_subcommand_flag("discover_project.py", "enter", "--pick")
        helpers.require_subcommand_flag("discover_project.py", "enter", "--top-k")
        helpers.require_subcommand_flag("discover_project.py", "enter", "--seed")
        self._created(agent="A-random-owner", client="dsh", extra=("--max-concurrency", "6"))
        for index in range(6):
            self.create_task(title="Random pickup task %d" % index, type="implementation",
                             required_capabilities=["implementation"],
                             priority=90 - index * 5, ready=True, agent="A-random-owner")
        board_body = self.enter_ok("--goal-text", self.GOAL, "--capabilities", self.CAPS,
                                   agent="A-random-owner", client="dsh")
        candidates = helpers.find_first_key(board_body, "candidates") or []
        eligible = [helpers.task_id_of(candidate) for candidate in candidates]
        top_k = 5
        self.assertGreaterEqual(len(eligible), top_k,
                                msg="CONTRACT §13 A16.2/A16.3: enter exposes the top-k candidates")
        top_ids = eligible[:top_k]
        board = helpers.find_first_key(board_body, "board") or {}
        self.assertEqual(board.get("tasks"), 6,
                         msg="CONTRACT §13 A16.3: all six tasks exist on the board")

        def run_pick(seed, agent, label):
            clone = self._clone_home(label)
            args = ["--goal-text", self.GOAL, "--capabilities", self.CAPS,
                    "--pick", "random", "--top-k", str(top_k)]
            if seed is not None:
                args += ["--seed", str(seed)]
            args.append("--claim")
            body_pick = self.enter_ok(*args, agent=agent, client="dsh", home=str(clone))
            pick_data = self._pick_fields(body_pick)
            claimed = helpers.find_first_key(body_pick, "claimed")
            chosen = helpers.task_id_of(pick_data.get("chosen_task_id")) or helpers.task_id_of(claimed)
            self.assertIsNotNone(chosen, msg="CONTRACT §13 A16.3: pick names the chosen task")
            self.assertIn(chosen, top_ids,
                          msg="CONTRACT §13 A16.3: random pick stays inside the eligible top-k")
            self.assertEqual(helpers.task_id_of(claimed), chosen,
                             msg="CONTRACT §13 A16.3: claimed task == pick.chosen_task_id")
            self.assertEqual(pick_data.get("strategy"), "random")
            self.assertEqual(int(pick_data.get("top_k", 0)), top_k)
            self.assertIsInstance(pick_data.get("alternatives") or [], list)
            return chosen, pick_data

        same_a, _ = run_pick(7, "A-random-owner", "seed7-a")
        same_b, _ = run_pick(7, "A-random-owner", "seed7-b")
        self.assertEqual(same_a, same_b,
                         msg="CONTRACT §13 A16.3: the same seed is reproducible")
        varied = {run_pick(seed, "A-random-owner", "seed%d" % seed)[0] for seed in (11, 22, 33, 44)}
        self.assertGreaterEqual(
            len(varied), 2,
            msg="CONTRACT §13 A16.3: different seeds vary the pick, got %r" % (varied,))
        _, pick_one = run_pick(None, "A-random-owner", "agent-one")
        _, pick_two = run_pick(None, "A-claude-random", "agent-two")
        self.assertNotEqual(pick_one.get("seed"), pick_two.get("seed"),
                            msg="CONTRACT §13 A16.3: default seed depends on the agent")

    # -- 4b. explore pickup -------------------------------------------------------------
    def test_explore_pickup_prefers_low_coverage(self):
        helpers.require_subcommand_flag("discover_project.py", "enter", "--pick")
        self._created(agent="A-explorer", client="qwen", caps="research,testing")
        high = self.create_task(title="Design the shared-drive retry policy",
                                type="implementation", required_capabilities=["research"],
                                priority=90, ready=True, agent="A-explorer")
        low = self.create_task(title="Implement the shared-drive retry layer",
                               type="implementation", required_capabilities=["implementation"],
                               priority=20, ready=True, agent="A-explorer")
        body = self.enter_ok("--goal-text", self.GOAL, "--capabilities", "research,testing",
                             "--pick", "explore", "--claim", agent="A-explorer", client="qwen")
        pick_data = self._pick_fields(body)
        claimed = helpers.find_first_key(body, "claimed")
        chosen = helpers.task_id_of(pick_data.get("chosen_task_id")) or helpers.task_id_of(claimed)
        self.assertEqual(pick_data.get("strategy"), "explore")
        self.assertEqual(chosen, low,
                         msg="CONTRACT §13 A16.3: explore prefers capability_coverage < 0.5")
        self.assertNotEqual(chosen, high)
        self.assertEqual(helpers.task_id_of(claimed), low)

    # -- 4c. jitter validation ----------------------------------------------------------
    def test_jitter_is_bounded_or_rejected(self):
        helpers.require_subcommand_flag("discover_project.py", "enter", "--jitter-ms")
        self._created(agent="A-jitter-owner", client="dsh", extra=("--max-concurrency", "5"))
        for index in range(3):
            self.create_task(title="Jitter pickup task %d" % index, type="implementation",
                             required_capabilities=["implementation"],
                             priority=90 - index * 10, ready=True, agent="A-jitter-owner")

        positive_home = self._clone_home("jitter-positive")
        started = time.monotonic()
        positive = self.enter("--goal-text", self.GOAL, "--capabilities", self.CAPS,
                              "--pick", "random", "--seed", "3", "--jitter-ms", "6000",
                              "--claim", agent="A-jitter-owner", client="dsh",
                              home=str(positive_home))
        elapsed = time.monotonic() - started
        if positive.returncode != 0:
            self.assert_failure(positive, exit_codes=(2,),
                                note="CONTRACT §13 A16.3: jitter above the cap may be rejected")
        else:
            self.assert_ok(positive, "discover_project")
            self.assertLess(elapsed, 15.0,
                            msg="CONTRACT §13 A16.3: --jitter-ms >5000 must be capped at 5000ms "
                                "instead of sleeping unbounded")

        negative_home = self._clone_home("jitter-negative")
        negative = self.enter("--goal-text", self.GOAL, "--capabilities", self.CAPS,
                              "--pick", "random", "--jitter-ms", "-1", "--claim",
                              agent="A-jitter-owner", client="dsh", home=str(negative_home))
        self.assert_failure(negative, exit_codes=(2,),
                            note="CONTRACT §13 A16.3: negative --jitter-ms is invalid")

    # -- 5a. verify-share ---------------------------------------------------------------
    def test_verify_share_json_shape_and_cleanup(self):
        helpers.require_subcommand("swarm.py", "verify-share")
        result = self.cli("swarm.py", "verify-share", "--concurrency", "4", project=False)
        body = self.assert_ok(result, "swarm")
        data = body.get("data") or {}
        for key in ("home", "checks", "latency_ms", "recommendations"):
            self.assertIn(key, data,
                          msg="CONTRACT §13 A16.1: verify-share data must include %r, got %r"
                              % (key, sorted(data)))
        self.assertEqual(Path(str(data["home"])).resolve(), self.home.resolve())
        checks = data["checks"]
        self.assertIsInstance(checks, list)
        self.assertTrue(checks, msg="CONTRACT §13 A16.1: verify-share runs checks")
        for check in checks:
            self.assertIsInstance(check, dict)
            self.assertEqual(set(check.keys()), {"name", "ok", "detail", "ms"},
                             msg="CONTRACT §13 A16.1: check row shape is {name,ok,detail,ms}, got %r"
                                 % (sorted(check),))
            self.assertIs(check["ok"], True,
                          msg="CONTRACT §13 A16.1: critical check %r must pass locally: %r"
                              % (check.get("name"), check))
            self.assertIsInstance(check["ms"], (int, float))
        latency = data["latency_ms"]
        self.assertIsInstance(latency, dict)
        for key in ("median", "p95"):
            self.assertIn(key, latency)
            self.assertIsInstance(latency[key], (int, float))
            self.assertGreaterEqual(latency[key], 0)
        recommendations = data["recommendations"]
        self.assertIsInstance(recommendations, dict)
        self.assertGreaterEqual(int(recommendations.get("stale_lock_seconds_min", 0)), 120)
        self.assertGreaterEqual(int(recommendations.get("lease_seconds_min", 0)), 300)
        self.assertGreaterEqual(int(recommendations.get("poll_interval_seconds", 0)), 5)
        self.assertIsInstance(recommendations.get("notes"), list)
        share_check = self.home / ".share-check"
        leftovers = [path for path in share_check.rglob("*")] if share_check.is_dir() else []
        self.assertEqual(leftovers, [],
                         msg="CONTRACT §13 A16.1: verify-share cleans up .share-check, found %r"
                             % ([path.name for path in leftovers],))

        broken_home = self.home / "broken-share-home"
        broken_home.mkdir()
        self.init_home(home=str(broken_home))
        helpers.write_text_file(broken_home / ".share-check", "blocked\n")
        broken = self.cli("swarm.py", "verify-share", "--concurrency", "2", project=False,
                          home=str(broken_home))
        self.assert_failure(broken, exit_codes=(2,),
                            note="CONTRACT §13 A16.1: exit 2 when critical checks cannot pass")

    # -- 5b. init_swarm.py check latency warning structure ------------------------------
    def test_init_check_latency_warning_structure(self):
        result = self.cli("init_swarm.py", "check", project=False)
        body = self.assert_ok(result, "init_swarm")
        latency = helpers.find_first_key(body, "latency_ms")
        if latency is None:
            latency = helpers.find_first_key(body, "latency")
        warnings = helpers.find_first_key(body, "warnings")
        if latency is None and warnings is None:
            raise unittest.SkipTest(
                "blocked: init_swarm.py check has no latency/warning structure yet "
                "(CONTRACT §13 A16.1); repro: cd %s && python scripts/init_swarm.py check "
                "--home <tmp> --json" % helpers.SKILL_ROOT)
        self.assertIs(helpers.find_first_key(body, "healthy"), True,
                      msg="CONTRACT §13 A16.1: init check stays healthy (warning, not failure)")
        if isinstance(latency, dict):
            for key in ("median", "p95"):
                if key in latency:
                    self.assertIsInstance(latency[key], (int, float))
                    self.assertGreaterEqual(latency[key], 0)
        elif latency is not None:
            self.assertIsInstance(latency, (int, float))
            self.assertGreaterEqual(latency, 0)
        if warnings is not None:
            self.assertIsInstance(warnings, list)

    # -- 7. shared-home cross-agent verification ----------------------------------------
    def test_shared_home_cross_agent_verification(self):
        self._created(agent="A-share-a", client="dsh")
        project_id = self._project_id()
        task = self.create_task(title="Cross-machine delivery task", type="implementation",
                                outputs=["artifacts/shared-report.md"],
                                acceptance_criteria=["shared artifact hash verifies"],
                                required_capabilities=["implementation"], ready=True,
                                agent="A-share-a")
        self.claim_ok(task, lease=300, agent="A-share-a")
        artifact = helpers.project_dir(self.home, project_id) / "artifacts" / "shared-report.md"
        helpers.write_text_file(artifact, "content written by machine A on the shared drive\n")
        digest, size = helpers.sha256_of(artifact)
        delivery_draft = {
            "project_id": project_id,
            "task_id": task,
            "agent_id": "A-share-a",
            "summary": "Machine A delivered the shared artifact.",
            "artifacts": [{"path": "artifacts/shared-report.md", "sha256": digest, "bytes": size}],
            "tests": [{"command": "python -c \"print(1)\"", "exit_code": 0, "result_path": None}],
            "acceptance": [{"criterion": "shared artifact hash verifies", "passed": True,
                            "evidence": "artifacts/shared-report.md#L1"}],
            "known_limits": [],
            "follow_ups": [],
        }
        body_b = self.enter_ok("--goal-text", self.GOAL, "--capabilities", self.CAPS,
                               agent="A-share-b", client="claude-code")
        self.assertEqual(helpers.find_first_key(body_b, "action"), "joined")
        board = helpers.find_first_key(body_b, "board") or {}
        self.assertEqual(board.get("live_claims"), 1,
                         msg="CONTRACT §13 A16.1/A16.2: machine B sees A's claim on the shared home")
        claim = helpers.read_live_claim(self.home, project_id, task)
        self.assertEqual(claim.get("agent_id"), "A-share-a")
        status = self.cli("claim_task.py", "status", "--task", task, agent="A-share-b")
        status_body = self.assert_ok(status, "claim_task")
        holder = helpers.find_first_key(status_body, "agent_id")
        if holder is None:
            holder = (helpers.find_claim_doc(status_body) or {}).get("agent_id")
        self.assertEqual(holder, "A-share-a",
                         msg="CONTRACT §13 A16.2: B reads A's live claim from the shared home")

        draft_path = self.write_json(self.next_draft_path("delivery"), delivery_draft)
        submit = self.cli("validate_delivery.py", "submit", "--task", task,
                          "--file", str(draft_path), agent="A-share-a")
        submit_body = self.assert_ok(submit, "validate_delivery")
        delivery_id = helpers.find_first_key(submit_body, "delivery_id")
        self.assertIsNotNone(delivery_id)
        self.assertEqual(helpers.read_delivery(self.home, project_id, delivery_id).get("status"),
                         "submitted")
        # v1.11 handoff: submit releases A's claim; the delivery is the handoff
        # artifact B verifies, not a 30-minute dead lease.
        self.assertEqual(helpers.live_claim_files(self.home, project_id), [],
                         msg="submit must hand off: no live claim during review")

        verify = self.cli("validate_delivery.py", "verify", "--task", task,
                          "--by", "A-share-b", agent="A-share-b")
        self.assert_ok(verify, "validate_delivery")
        task_doc = self.task_doc(task)
        self.assertEqual(task_doc.get("status"), "completed")
        result = task_doc.get("result") or {}
        self.assertEqual(result.get("verified_by"), "A-share-b")
        result_artifacts = result.get("artifacts") or []
        self.assertTrue(result_artifacts)
        self.assertEqual(result_artifacts[0].get("sha256"), digest,
                         msg="CONTRACT §13 A16.1: machine B recomputes A's hash on the shared dir")
        self.assertEqual(helpers.read_delivery(self.home, project_id, delivery_id).get("status"),
                         "verified")


# ======================================================================================
# CONTRACT §13 A17 — incident regression: goal identity, duplicate healing, planner lease,
# archived read-only, swarm.py duplicates
# ======================================================================================

class A17Tests(SwarmCLITestCase):
    CAPS = "research,implementation,testing,verification,documentation"
    INCIDENT_BACKSLASH = "把D:" + chr(92) + "edrop 下的产品都各自做一个对应的视频"
    INCIDENT_FORWARD = "把D:/edrop 下的产品都各自做一个对应的视频"

    def setUp(self):
        super().setUp()
        helpers.require_subcommand("discover_project.py", "enter")

    # -- helpers -----------------------------------------------------------------------
    def enter(self, *args, agent=None, client=None, home=None):
        return self.cli("discover_project.py", "enter", *args, project=False, agent=agent,
                        client=client, home=home)

    def enter_ok(self, *args, agent=None, client=None, home=None):
        return self.assert_ok(self.enter(*args, agent=agent, client=client, home=home),
                              "discover_project")

    def _enter_created(self, goal, agent, client="dsh"):
        body = self.enter_ok("--goal-text", goal, "--capabilities", self.CAPS,
                             agent=agent, client=client)
        self.project = helpers.find_first_key(body, "project_id")
        return body

    def _project_dirs(self):
        return sorted(path for path in (self.home / "projects").glob("P-*") if path.is_dir())

    def _archive(self, project_id):
        project = helpers.read_project(self.home, project_id)
        result = self.cli("discover_project.py", "update", "--status", "archived",
                          "--expect-version", str(project.get("version")),
                          "--reason", "archived for A17 regression test", project=project_id)
        self.assert_ok(result, "discover_project")
        self.assertEqual(helpers.read_project(self.home, project_id).get("status"), "archived")

    # -- 1. goal normalization (A17.1) --------------------------------------------------
    def test_goal_normalization_incident_variants(self):
        helpers.require_a17("goal normalization")
        variants = [self.INCIDENT_BACKSLASH, self.INCIDENT_FORWARD,
                    "/agent-swarm " + self.INCIDENT_FORWARD,
                    "用 agent-swarm 执行：" + self.INCIDENT_FORWARD]
        project_ids, goal_keys = set(), set()
        for index, text in enumerate(variants):
            body = self.enter_ok("--goal-text", text, "--capabilities", self.CAPS,
                                 agent="A-a17-norm-%d" % index, client="dsh")
            project_ids.add(helpers.find_first_key(body, "project_id"))
            goal_keys.add(helpers.find_first_key(body, "goal_key"))
        self.assertEqual(len(project_ids), 1,
                         msg="CONTRACT §13 A17.1: incident text variants (backslash/forward-slash/"
                             "invocation prefixes) must share one project, got %r" % (project_ids,))
        self.assertEqual(len(goal_keys), 1,
                         msg="CONTRACT §13 A17.1: variants share one goal_key, got %r" % (goal_keys,))
        project_id = next(iter(project_ids))
        self.assertRegex(project_id, helpers.GOAL_PROJECT_ID_RE)
        self.assertRegex(next(iter(goal_keys)), helpers.GOAL_KEY_RE)
        different = self.enter_ok("--goal-text", "把数据库迁移到新的服务器并验证备份恢复",
                                  "--capabilities", self.CAPS,
                                  agent="A-a17-norm-other", client="zcode")
        self.assertNotEqual(helpers.find_first_key(different, "project_id"), project_id,
                            msg="CONTRACT §13 A17.1: a different goal is a different project")

    # -- 2. incident reproduction (A17.1/A17.2) ----------------------------------------
    def test_incident_reproduction_single_project(self):
        helpers.require_a17("incident reproduction")
        body_a = self.enter_ok("--goal-text", self.INCIDENT_BACKSLASH, "--capabilities", self.CAPS,
                               agent="A-zcode-incident", client="zcode")
        project_id = helpers.find_first_key(body_a, "project_id")
        self.assertEqual(helpers.find_first_key(body_a, "action"), "created")
        body_b = self.enter_ok("--goal-text", self.INCIDENT_FORWARD, "--capabilities", self.CAPS,
                               agent="A-workbuddy-incident", client="workbuddy")
        self.assertEqual(helpers.find_first_key(body_b, "project_id"), project_id,
                         msg="A17 incident: the D:/edrop variant must join the D:\\edrop project")
        self.assertEqual(helpers.find_first_key(body_b, "action"), "joined")
        self.assertEqual(helpers.find_first_key(body_b, "matched_by"), "deterministic")
        self.assertEqual(helpers.find_first_key(body_b, "matched_project_id"), project_id)
        body_c = self.enter_ok("--goal-text", self.INCIDENT_BACKSLASH, "--capabilities", self.CAPS,
                               agent="A-dsh-incident", client="dsh")
        self.assertEqual(helpers.find_first_key(body_c, "project_id"), project_id)
        self.assertEqual(helpers.find_first_key(body_c, "action"), "joined")
        self.assertEqual(len(self._project_dirs()), 1,
                         msg="A17 incident: exactly one project directory (no competing project)")
        plan_leases = sorted((helpers.project_dir(self.home, project_id) / "board")
                             .glob("plan.lease.json"))
        self.assertLessEqual(len(plan_leases), 1,
                             msg="A17 incident: at most one planning lease may exist")

    # -- 3. similarity fallback (A17.2) -------------------------------------------------
    def test_similarity_fallback_and_short_goal_exact(self):
        helpers.require_a17("similarity fallback")
        base = ("Deliver one short video for every product listed in the manifest under D:/edrop, "
                "including captions and thumbnails.")
        body = self.enter_ok("--goal-text", base, "--capabilities", self.CAPS,
                             agent="A-sim-owner", client="dsh")
        project_id = helpers.find_first_key(body, "project_id")
        self.project = project_id
        self.assertEqual(helpers.find_first_key(body, "action"), "created")

        exact = self.enter_ok("--goal-text", base, "--capabilities", self.CAPS,
                              agent="A-sim-exact", client="qwen")
        self.assertEqual(helpers.find_first_key(exact, "action"), "joined")
        self.assertEqual(helpers.find_first_key(exact, "matched_by"), "deterministic")

        similar = self.enter_ok("--goal-text", base + " please", "--capabilities", self.CAPS,
                                agent="A-sim-late", client="claude-code")
        self.assertEqual(helpers.find_first_key(similar, "project_id"), project_id,
                         msg="CONTRACT §13 A17.2: similarity fallback joins the existing project")
        self.assertEqual(helpers.find_first_key(similar, "action"), "joined")
        self.assertEqual(helpers.find_first_key(similar, "matched_by"), "goal_similarity")
        self.assertEqual(helpers.find_first_key(similar, "matched_project_id"), project_id)
        similarity = helpers.find_first_key(similar, "goal_similarity")
        self.assertIsInstance(similarity, (int, float))
        self.assertGreaterEqual(float(similarity), 0.92,
                                msg="CONTRACT §13 A17.2: reported similarity >= threshold")

        other = self.enter_ok("--goal-text",
                              "Audit the object-storage lifecycle policies for compliance gaps.",
                              "--capabilities", self.CAPS, agent="A-sim-other", client="zcode")
        self.assertNotEqual(helpers.find_first_key(other, "project_id"), project_id,
                            msg="CONTRACT §13 A17.2: a genuinely different goal creates a new project")
        self.assertEqual(helpers.find_first_key(other, "action"), "created")

        short_body = self.enter_ok("--goal-text", "make all videos", "--capabilities", self.CAPS,
                                   agent="A-short-owner", client="dsh")
        short_project = helpers.find_first_key(short_body, "project_id")
        self.assertEqual(helpers.find_first_key(short_body, "action"), "created")
        near = self.enter_ok("--goal-text", "make all video", "--capabilities", self.CAPS,
                             agent="A-short-late", client="qwen")
        self.assertNotEqual(helpers.find_first_key(near, "project_id"), short_project,
                            msg="CONTRACT §13 A17.2: goals shorter than 20 normalized chars need "
                                "exact equality")
        self.assertEqual(helpers.find_first_key(near, "action"), "created")

    # -- 4. planning lease (A17.3) ------------------------------------------------------
    def test_planning_lease_single_planner(self):
        helpers.require_a17("planning lease")
        goal = "A17 planning lease: exactly one client plans the product video program."
        body_a = self._enter_created(goal, "A-planner-a")
        project_id = self.project
        self.assertIs(helpers.find_first_key(body_a, "needs_plan"), True)
        planning_a = helpers.find_first_key(body_a, "planning") or {}
        self.assertIs(planning_a.get("owner"), True,
                      msg="CONTRACT §13 A17.3: the first entrant owns planning")
        self.assertEqual(planning_a.get("holder"), "A-planner-a")
        self.assertRegex(str(planning_a.get("lease_until")), helpers.TS_RE)

        lease_path = helpers.project_dir(self.home, project_id) / "board" / "plan.lease.json"
        self.assertTrue(lease_path.is_file(),
                        msg="CONTRACT §13 A17.3: <project>/board/plan.lease.json must exist")
        lease = helpers.read_json_file(lease_path)
        for key in ("project_id", "agent_id", "client", "session_id", "token", "created_at",
                    "lease_until", "version"):
            self.assertIn(key, lease, msg="CONTRACT §13 A17.3: lease field %r missing" % key)
        self.assertEqual(lease.get("project_id"), project_id)
        self.assertEqual(lease.get("agent_id"), "A-planner-a")
        self.assertRegex(str(lease.get("token")), "^[0-9a-f]{8}$")
        self.assertRegex(str(lease.get("lease_until")), helpers.TS_RE)

        body_b = self.enter_ok("--goal-text", goal, "--capabilities", self.CAPS,
                               agent="A-planner-b", client="claude-code")
        self.assertIs(helpers.find_first_key(body_b, "needs_plan"), False,
                      msg="CONTRACT §13 A17.3: a second entrant must not plan")
        planning_b = helpers.find_first_key(body_b, "planning") or {}
        self.assertIs(planning_b.get("owner"), False)
        self.assertEqual(planning_b.get("holder"), "A-planner-a")
        self.assertEqual(helpers.find_first_key(body_b, "wait_status"), "planning",
                         msg="CONTRACT §13 A17.3: wait_status gains 'planning'")

        blocked = self.create_task(expect_failure=True, agent="A-planner-b",
                                   title="Second planner must not create the first task",
                                   ready=True, required_capabilities=["implementation"])
        self.assert_failure(blocked, code="PLANNING_LEASE_HELD", exit_codes=(3,),
                            note="CONTRACT §13 A17.3: first task create while another planner "
                                 "holds the lease -> exit 3 PLANNING_LEASE_HELD")
        self.assertEqual(
            sorted((helpers.project_dir(self.home, project_id) / "board" / "tasks").glob("*.json")),
            [], msg="the blocked planner must not write a task")

        self.create_task(agent="A-planner-a", ready=True,
                         title="Plan the product video batch",
                         required_capabilities=["implementation"])
        self.assertFalse(lease_path.exists(),
                         msg="CONTRACT §13 A17.3: the planner's first task ends the planning lease")

        body_c = self.enter_ok("--goal-text", goal, "--capabilities", self.CAPS,
                               agent="A-planner-c", client="qwen")
        self.assertIs(helpers.find_first_key(body_c, "needs_plan"), False)
        candidates = helpers.find_first_key(body_c, "candidates") or []
        self.assertTrue(candidates,
                        msg="CONTRACT §13 A17.3: later entrants see candidate tasks after planning")

    # -- 4b. planning lease expiry ------------------------------------------------------
    def test_planning_lease_expiry_allows_new_planner(self):
        helpers.require_a17("planning lease expiry")
        goal = "A17 expired planning lease: another client takes over planning after expiry."
        self._enter_created(goal, "A-planner-exp-owner")
        project_id = self.project
        lease_path = helpers.project_dir(self.home, project_id) / "board" / "plan.lease.json"
        lease = helpers.read_json_file(lease_path)
        lease["created_at"] = helpers.ts_seconds_ago(1200)
        lease["lease_until"] = helpers.ts_seconds_ago(300)
        helpers.write_json_file(lease_path, lease)

        body_new = self.enter_ok("--goal-text", goal, "--capabilities", self.CAPS,
                                 agent="A-planner-exp-new", client="zcode")
        self.assertIs(helpers.find_first_key(body_new, "needs_plan"), True,
                      msg="CONTRACT §13 A17.3: an expired lease lets another agent acquire planning")
        planning = helpers.find_first_key(body_new, "planning") or {}
        self.assertIs(planning.get("owner"), True)
        self.assertEqual(planning.get("holder"), "A-planner-exp-new")

    # -- 5a. archived guard (A17.4) -----------------------------------------------------
    def test_archived_guard_mutations_and_read_only(self):
        helpers.require_a17("archived guard")
        active_body = self.enter_ok("--goal-text",
                                    "A17 archived guard: active target project.",
                                    "--capabilities", self.CAPS,
                                    agent="A-arch-active", client="dsh")
        active_project = helpers.find_first_key(active_body, "project_id")
        self._enter_created("A17 archived guard: project that will be archived.", "A-arch-owner")
        project_id = self.project
        first = self.create_task(agent="A-arch-owner", ready=True,
                                 title="Archived guard first task",
                                 required_capabilities=["implementation"])
        second = self.create_task(agent="A-arch-owner", ready=True,
                                  title="Archived guard second task",
                                  required_capabilities=["implementation"])
        self.claim_ok(first, lease=300, agent="A-arch-owner")
        artifact = helpers.project_dir(self.home, project_id) / "artifacts" / "archived-report.md"
        helpers.write_text_file(artifact, "archived guard artifact\n")
        digest, size = helpers.sha256_of(artifact)
        delivery_draft = {
            "project_id": project_id,
            "task_id": first,
            "agent_id": "A-arch-owner",
            "summary": "Delivery submitted before the project was archived.",
            "artifacts": [{"path": "artifacts/archived-report.md", "sha256": digest, "bytes": size}],
            "tests": [{"command": "python --version", "exit_code": 0, "result_path": None}],
            "acceptance": [{"criterion": "artifact exists and was verified", "passed": True,
                            "evidence": "artifacts/archived-report.md#L1"}],
            "known_limits": [],
            "follow_ups": [],
        }
        draft_path = self.write_json(self.next_draft_path("delivery"), delivery_draft)
        submit = self.cli("validate_delivery.py", "submit", "--task", first,
                          "--file", str(draft_path), agent="A-arch-owner")
        submit_body = self.assert_ok(submit, "validate_delivery")
        self.assertIsNotNone(helpers.find_first_key(submit_body, "delivery_id"))

        self._archive(project_id)

        claim_archived = self.claim(second, lease=60, agent="A-arch-owner")
        self.assert_failure(claim_archived, code="PROJECT_ARCHIVED", exit_codes=(4,),
                            note="CONTRACT §13 A17.4: claim on an archived project")
        start_archived = self.cli("claim_task.py", "start", "--task", first,
                                  agent="A-arch-owner")
        self.assert_failure(start_archived, code="PROJECT_ARCHIVED", exit_codes=(4,),
                            note="CONTRACT §13 A17.4: start on an archived project")
        create_archived = self.create_task(expect_failure=True, agent="A-arch-owner",
                                           title="Archived guard forbidden task", ready=True,
                                           required_capabilities=["implementation"])
        self.assert_failure(create_archived, code="PROJECT_ARCHIVED", exit_codes=(4,),
                            note="CONTRACT §13 A17.4: create task on an archived project")
        submit_archived = self.cli("validate_delivery.py", "submit", "--task", first,
                                   "--file", str(draft_path), agent="A-arch-owner")
        self.assert_failure(submit_archived, code="PROJECT_ARCHIVED", exit_codes=(4,),
                            note="CONTRACT §13 A17.4: submit on an archived project")
        verify_archived = self.cli("validate_delivery.py", "verify", "--task", first,
                                   "--by", "A-arch-active", agent="A-arch-active")
        self.assert_failure(verify_archived, code="PROJECT_ARCHIVED", exit_codes=(4,),
                            note="CONTRACT §13 A17.4: verify on an archived project")
        link_into = self.cli("discover_project.py", "link", "--to", project_id,
                             "--relation", "related", "--reason", "target is archived",
                             project=active_project)
        self.assert_failure(link_into, code="PROJECT_ARCHIVED", exit_codes=(4,),
                            note="CONTRACT §13 A17.4: link target archived")

        link_out = self.cli("discover_project.py", "link", "--to", active_project,
                            "--relation", "superseded_by",
                            "--reason", "archived duplicate points at the live project",
                            project=project_id)
        self.assert_ok(link_out, "discover_project")  # documented exception: archived source -> active target

        status = self.cli("swarm.py", "status", project=project_id)
        self.assert_ok(status, "swarm")
        show = self.cli("discover_project.py", "show", project=project_id)
        self.assert_ok(show, "discover_project")

    # -- 5b. archived deterministic entry -----------------------------------------------
    def test_archived_deterministic_goal_enter_exits_5(self):
        helpers.require_a17("archived deterministic enter")
        goal = "A17 archived deterministic goal: re-entry must not create a second project."
        self._enter_created(goal, "A-arch-det-owner")
        project_id = self.project
        dirs_before = len(self._project_dirs())
        self._archive(project_id)
        result = self.enter("--goal-text", goal, "--capabilities", self.CAPS,
                            agent="A-arch-det-late", client="claude-code")
        body = self.assert_failure(result, code="PROJECT_ARCHIVED", exit_codes=(5,),
                                   note="CONTRACT §13 A17.2/A17.4: archived deterministic goal -> exit 5")
        self.assertIsInstance((body.get("error") or {}).get("details"), dict)
        self.assertEqual(len(self._project_dirs()), dirs_before,
                         msg="CONTRACT §13 A17.2: an archived deterministic goal must not create "
                             "a second project")

    # -- 6a. duplicates ignores archived (A17.5) ----------------------------------------
    def test_duplicates_excludes_archived(self):
        helpers.require_subcommand("swarm.py", "duplicates")
        goal = "A17 duplicate detector: identical normalized goal for the video program."
        alpha = helpers.find_first_key(self.create_project(name="Duplicate Alpha", goal=goal),
                                       "project_id")
        beta = helpers.find_first_key(
            self.create_project(name="Duplicate Beta", goal=goal, force_new=True), "project_id")
        gamma = helpers.find_first_key(
            self.create_project(name="Duplicate Gamma", goal=goal, force_new=True), "project_id")
        self.assertEqual(len({alpha, beta, gamma}), 3)
        self._archive(alpha)

        result = self.cli("swarm.py", "duplicates", project=False)
        body = self.assert_ok(result, "swarm")
        groups = helpers.find_first_key(body, "groups")
        self.assertIsInstance(groups, list)
        listed = set()
        for group in groups:
            self.assertIsInstance(group, dict)
            for row in group.get("projects") or []:
                listed.add(row.get("project_id"))
        self.assertNotIn(alpha, listed,
                         msg="CONTRACT §13 A17.5: archived projects are excluded from duplicate groups")
        self.assertIn(beta, listed, msg="CONTRACT §13 A17.5: active duplicate projects are listed")
        self.assertIn(gamma, listed)

    # -- 6b. duplicates grouping + canonical suggestion ---------------------------------
    def test_duplicates_groups_active_with_canonical(self):
        helpers.require_subcommand("swarm.py", "duplicates")
        goal = "A17 duplicate detector canonical rules: identical normalized goal."
        first = helpers.find_first_key(
            self.create_project(name="Canonical Candidate One", goal=goal), "project_id")
        self.project = first
        self.join_agent()
        self.create_task(agent=self.AGENT, ready=True, title="Canonical task one",
                         required_capabilities=["implementation"])
        self.create_task(agent=self.AGENT, ready=True, title="Canonical task two",
                         required_capabilities=["implementation"])
        second = helpers.find_first_key(
            self.create_project(name="Canonical Candidate Two", goal=goal, force_new=True),
            "project_id")
        self.assertNotEqual(first, second)

        result = self.cli("swarm.py", "duplicates", project=False)
        body = self.assert_ok(result, "swarm")
        groups = helpers.find_first_key(body, "groups")
        self.assertIsInstance(groups, list)
        self.assertEqual(len(groups), 1,
                         msg="CONTRACT §13 A17.5: two active duplicates form one group")
        group = groups[0]
        self.assertEqual(set(group.keys()),
                         {"goal_key", "goal", "projects", "suggested_canonical", "reason"})
        rows = group.get("projects") or []
        self.assertEqual({row.get("project_id") for row in rows}, {first, second})
        for row in rows:
            self.assertEqual(set(row.keys()),
                             {"project_id", "status", "created_at", "updated_at", "tasks",
                              "live_claims", "agents", "completion_ratio"})
        self.assertEqual(group.get("suggested_canonical"), first,
                         msg="CONTRACT §13 A17.5: most tasks wins the canonical suggestion")
        self.assertTrue(str(group.get("reason") or ""),
                        msg="CONTRACT §13 A17.5: reason explains the canonical suggestion")


# ======================================================================================
# CONTRACT §13 A18 — worker fan-out: roles/parent metadata, capacity guard,
# swarm.py agents, assigned/pull claims
# ======================================================================================

class A18Tests(SwarmCLITestCase):
    CAPS = "research,implementation,testing,verification,documentation"
    GOAL = "A18 worker fan-out: one coordinator plus worker agents on one shared board."

    def setUp(self):
        super().setUp()
        helpers.require_subcommand("discover_project.py", "enter")

    # -- helpers -----------------------------------------------------------------------
    def _write_config(self, **defaults):
        path = self.home / "swarm.config.json"
        config = helpers.read_json_file(path) if path.is_file() else {"version": 1}
        config.setdefault("defaults", {}).update(defaults)
        helpers.write_json_file(path, config)

    def enter(self, *args, agent=None, client=None, home=None):
        return self.cli("discover_project.py", "enter", *args, project=False, agent=agent,
                        client=client, home=home)

    def enter_ok(self, *args, agent=None, client=None, home=None):
        return self.assert_ok(self.enter(*args, agent=agent, client=client, home=home),
                              "discover_project")

    def enter_role(self, *, agent, client, role="worker", parent=None, goal=None, extra=()):
        args = ["--goal-text", goal or self.GOAL, "--capabilities", self.CAPS, "--role", role]
        if parent:
            args += ["--parent-agent", parent]
        args += list(extra)
        body = self.enter_ok(*args, agent=agent, client=client)
        if self.project is None:
            self.project = helpers.find_first_key(body, "project_id")
        return body

    def _agent_doc(self, project_id, agent_id):
        path = helpers.project_dir(self.home, project_id) / "agents" / (agent_id + ".json")
        return helpers.read_json_file(path)

    def _agents_output(self, project_id):
        return self.assert_ok(self.cli("swarm.py", "agents", project=project_id), "swarm")

    def _client_capacity(self, body):
        capacity = helpers.find_first_key(body, "client_capacity")
        self.assertIsInstance(
            capacity, dict,
            msg="CONTRACT §13 A18.1: enter data must include client_capacity, got %r" % (capacity,))
        return capacity

    # -- 1. roles + parent metadata persisted ------------------------------------------
    def test_roles_and_parent_metadata_persisted(self):
        helpers.require_a18("roles/parent metadata")
        helpers.require_a18_agents("roles/parent metadata")
        coord = self.enter_ok("--goal-text", self.GOAL, "--capabilities", self.CAPS,
                              agent="A-dsh-t1", client="dsh")
        project_id = helpers.find_first_key(coord, "project_id")
        self.project = project_id
        worker = self.enter_role(agent="A-dsh-t1-w1", client="dsh", role="worker",
                                 parent="A-dsh-t1")
        self.assertEqual(helpers.find_first_key(worker, "project_id"), project_id)

        joined = self.cli("discover_project.py", "join", "--role", "worker",
                          "--parent-agent", "A-dsh-t1",
                          agent="A-dsh-t1-w2", client="dsh")
        self.assert_ok(joined, "discover_project")

        coord_doc = self._agent_doc(project_id, "A-dsh-t1")
        self.assertEqual((coord_doc.get("metadata") or {}).get("role"), "coordinator",
                         msg="CONTRACT §13 A18.1: coordinators default to role=coordinator")
        worker_doc = self._agent_doc(project_id, "A-dsh-t1-w1")
        metadata = worker_doc.get("metadata") or {}
        self.assertEqual(metadata.get("role"), "worker")
        self.assertEqual(metadata.get("parent_agent"), "A-dsh-t1")
        self.assertEqual(worker_doc.get("max_concurrency"), 1,
                         msg="CONTRACT §13 A18.1: workers default max_concurrency=1")
        joined_doc = self._agent_doc(project_id, "A-dsh-t1-w2")
        self.assertEqual((joined_doc.get("metadata") or {}).get("role"), "worker",
                         msg="CONTRACT §13 A18.1: join --role records the worker role")

        body = self._agents_output(project_id)
        rows = helpers.find_first_key(body, "agents") or []
        row = next((entry for entry in rows if entry.get("agent_id") == "A-dsh-t1-w1"), None)
        self.assertIsNotNone(row, msg="CONTRACT §13 A18.2: swarm.py agents lists worker agents")
        self.assertEqual(row.get("role"), "worker")
        self.assertEqual(row.get("parent_agent"), "A-dsh-t1")

    # -- 2. capacity guard -------------------------------------------------------------
    def test_capacity_guard_per_client(self):
        helpers.require_a18("capacity guard")
        self._write_config(max_agents_per_client=3, agent_stale_seconds=60)
        coord = self.enter_ok("--goal-text", self.GOAL, "--capabilities", self.CAPS,
                              agent="A-dsh-cap", client="dsh")
        project_id = helpers.find_first_key(coord, "project_id")
        self.project = project_id
        self.enter_role(agent="A-dsh-cap-w1", client="dsh", parent="A-dsh-cap")
        self.enter_role(agent="A-dsh-cap-w2", client="dsh", parent="A-dsh-cap")

        fourth = self.enter("--goal-text", self.GOAL, "--capabilities", self.CAPS,
                            "--role", "worker", "--parent-agent", "A-dsh-cap",
                            agent="A-dsh-cap-w3", client="dsh")
        body = self.assert_failure(fourth, code="CLIENT_CAPACITY_EXCEEDED", exit_codes=(5,),
                                   note="CONTRACT §13 A18.2: a fourth agent for one client at "
                                        "capacity 3 -> exit 5 CLIENT_CAPACITY_EXCEEDED")
        details = (body.get("error") or {}).get("details") or {}
        self.assertEqual(details.get("client"), "dsh")
        self.assertEqual(int(details.get("capacity", 0)), 3)
        self.assertGreaterEqual(int(details.get("active_agents", 0)), 3)

        other = self.enter_ok("--goal-text", self.GOAL, "--capabilities", self.CAPS,
                              agent="A-zcode-cap", client="zcode")
        self.assertIsNotNone(helpers.find_first_key(other, "project_id"),
                             msg="CONTRACT §13 A18.2: another client is unaffected by the cap")

        # backdate a worker past agent_stale_seconds -> its slot is free again
        stale_path = helpers.project_dir(self.home, project_id) / "agents" / "A-dsh-cap-w1.json"
        stale_doc = helpers.read_json_file(stale_path)
        stale_doc["last_seen"] = helpers.ts_seconds_ago(120)
        helpers.write_json_file(stale_path, stale_doc)
        self.enter_role(agent="A-dsh-cap-w3", client="dsh", parent="A-dsh-cap")

        # re-entering/heartbeating an existing agent is always allowed, even at capacity
        self.enter_role(agent="A-dsh-cap-w1", client="dsh", parent="A-dsh-cap")

    # -- 3. worker never plans ---------------------------------------------------------
    def test_worker_never_plans_on_empty_board(self):
        helpers.require_a18("worker never plans")
        body = self.enter_role(agent="A-dsh-t1-w1", client="dsh", parent="A-dsh-t1")
        project_id = helpers.find_first_key(body, "project_id")
        self.project = project_id
        self.assertIs(helpers.find_first_key(body, "needs_plan"), False,
                      msg="CONTRACT §13 A18.1: workers never plan")
        planning = helpers.find_first_key(body, "planning") or {}
        self.assertIs(planning.get("owner"), False)
        self.assertIn(helpers.find_first_key(body, "wait_status"), ("no_tasks", "planning"))
        lease_path = helpers.project_dir(self.home, project_id) / "board" / "plan.lease.json"
        self.assertFalse(lease_path.exists(),
                         msg="CONTRACT §13 A18.1: a worker is never granted the plan lease")

        coordinator = self.enter_ok("--goal-text", self.GOAL, "--capabilities", self.CAPS,
                                    agent="A-dsh-t1", client="dsh")
        self.assertIs(helpers.find_first_key(coordinator, "needs_plan"), True)
        planning_c = helpers.find_first_key(coordinator, "planning") or {}
        self.assertIs(planning_c.get("owner"), True)
        self.assertTrue(lease_path.is_file(),
                        msg="CONTRACT §13 A18.1: the coordinator acquires the plan lease")
        self.assertEqual(helpers.read_json_file(lease_path).get("agent_id"), "A-dsh-t1")

    # -- 4. assigned --task mode -------------------------------------------------------
    def test_assigned_mode_claims_requested_tasks(self):
        helpers.require_a18_assignment("assigned --task mode")
        self._write_config(max_agents_per_client=8, agent_stale_seconds=900)
        coord = self.enter_ok("--goal-text", self.GOAL, "--capabilities", self.CAPS,
                              agent="A-dsh-assign", client="dsh")
        project_id = helpers.find_first_key(coord, "project_id")
        self.project = project_id
        tasks = [self.create_task(agent="A-dsh-assign", ready=True,
                                  title="Assigned video task %d" % index,
                                  required_capabilities=["implementation"])
                 for index in range(3)]

        for index, task in enumerate(tasks):
            assignment = self.enter_role(agent="A-dsh-assign-w%d" % (index + 1), client="dsh",
                                         parent="A-dsh-assign",
                                         extra=("--claim", "--task", task))
            self.assertEqual(helpers.find_first_key(assignment, "requested_task_id"), task,
                             msg="CONTRACT §13 A18.1: assigned request is echoed back")
            self.assertEqual(helpers.find_first_key(assignment, "task_assignment"), "requested")
            self.assertEqual(helpers.task_id_of(helpers.find_first_key(assignment, "claimed")), task)

        live_claims = helpers.live_claim_files(self.home, project_id)
        self.assertEqual(len(live_claims), 3,
                         msg="CONTRACT §13 A18.4: three workers hold three live claims")
        holders = [helpers.read_live_claim(self.home, project_id, task).get("agent_id")
                   for task in tasks]
        self.assertEqual(len(set(holders)), 3,
                         msg="CONTRACT §13 A18.4: each worker holds its own distinct claim")
        self.assertEqual(set(holders),
                         {"A-dsh-assign-w1", "A-dsh-assign-w2", "A-dsh-assign-w3"})

        fallback = self.enter_role(agent="A-dsh-assign-w4", client="dsh",
                                   parent="A-dsh-assign",
                                   extra=("--claim", "--task", tasks[0]))
        self.assertEqual(helpers.find_first_key(fallback, "requested_task_id"), tasks[0])
        self.assertEqual(helpers.find_first_key(fallback, "task_assignment"), "fallback",
                         msg="CONTRACT §13 A18.1: requesting a taken task falls back")
        self.assertIsNone(helpers.find_first_key(fallback, "claimed"))
        self.assertEqual(len(helpers.live_claim_files(self.home, project_id)), 3,
                         msg="CONTRACT §13 A18.1: fallback never double-claims")
        self.assertEqual(helpers.read_live_claim(self.home, project_id, tasks[0]).get("agent_id"),
                         "A-dsh-assign-w1",
                         msg="CONTRACT §13 A18.1: the original claimant keeps the task")

    # -- 5. pull mode: concurrent workers get distinct tasks ---------------------------
    def test_pull_mode_concurrent_workers_get_distinct_tasks(self):
        helpers.require_a18("pull mode")
        self._write_config(max_agents_per_client=8, agent_stale_seconds=900)
        coord = self.enter_ok("--goal-text", self.GOAL, "--capabilities", self.CAPS,
                              agent="A-dsh-pull", client="dsh")
        project_id = helpers.find_first_key(coord, "project_id")
        self.project = project_id
        for index in range(4):
            self.create_task(agent="A-dsh-pull", ready=True,
                             title="Pull mode task %d" % index,
                             required_capabilities=["implementation"])
        workers = ("A-dsh-pull-w1", "A-dsh-pull-w2", "A-dsh-pull-w3")
        procs = []
        for worker in workers:
            proc, argv = self.popen(
                "discover_project.py", "enter", "--goal-text", self.GOAL,
                "--capabilities", self.CAPS, "--role", "worker",
                "--parent-agent", "A-dsh-pull", "--claim", "--pick", "random",
                agent=worker, client="dsh")
            procs.append((proc, argv))
        bodies = [self.assert_ok(self.finish(proc, argv), "discover_project")
                  for proc, argv in procs]
        claimed = [helpers.task_id_of(helpers.find_first_key(body, "claimed")) for body in bodies]
        self.assertNotIn(None, claimed,
                         msg="CONTRACT §13 A18.3: every concurrent pull worker claims a task")
        self.assertEqual(len(set(claimed)), len(workers),
                         msg="CONTRACT §13 A18.3: concurrent workers get distinct tasks, got %r"
                             % (claimed,))
        live_claims = helpers.live_claim_files(self.home, project_id)
        self.assertEqual(len(live_claims), len(workers))
        self.assertEqual({path.stem for path in live_claims}, set(claimed),
                         msg="CONTRACT §13 A18.3: exactly one live claim per worker")

    # -- 6. swarm.py agents exact JSON shape + stale flag ------------------------------
    def test_agents_json_shape_and_stale_flag(self):
        helpers.require_a18_agents("swarm.py agents")
        self._write_config(max_agents_per_client=3, agent_stale_seconds=60)
        coord = self.enter_ok("--goal-text", self.GOAL, "--capabilities", self.CAPS,
                              agent="A-dsh-agents", client="dsh")
        project_id = helpers.find_first_key(coord, "project_id")
        self.project = project_id
        self.enter_role(agent="A-dsh-agents-w1", client="dsh", parent="A-dsh-agents")
        worker_path = helpers.project_dir(self.home, project_id) / "agents" / "A-dsh-agents-w1.json"
        worker_doc = helpers.read_json_file(worker_path)
        worker_doc["last_seen"] = helpers.ts_seconds_ago(120)
        helpers.write_json_file(worker_path, worker_doc)
        project_before = helpers.read_project(self.home, project_id)

        body = self._agents_output(project_id)
        data = body.get("data") or {}
        self.assertEqual(set(data.keys()), {"agents", "clients"},
                         msg="CONTRACT §13 A18.2: agents data shape is {agents, clients}")
        agent_fields = {"agent_id", "client", "role", "parent_agent", "status", "last_seen",
                        "stale", "current_tasks", "max_concurrency"}
        rows = data["agents"]
        for row in rows:
            self.assertEqual(set(row.keys()), agent_fields,
                             msg="CONTRACT §13 A18.2: agent row shape, got %r" % (sorted(row),))
        worker_row = next(row for row in rows if row["agent_id"] == "A-dsh-agents-w1")
        coord_row = next(row for row in rows if row["agent_id"] == "A-dsh-agents")
        self.assertIs(worker_row["stale"], True,
                      msg="CONTRACT §13 A18.2: stale=true after last_seen exceeds agent_stale_seconds")
        self.assertIs(coord_row["stale"], False)
        self.assertEqual(worker_row["role"], "worker")
        self.assertEqual(worker_row["parent_agent"], "A-dsh-agents")

        client_fields = {"client", "capacity", "agents", "active", "slots_free"}
        clients = data["clients"]
        self.assertTrue(clients)
        for row in clients:
            self.assertEqual(set(row.keys()), client_fields,
                             msg="CONTRACT §13 A18.2: client row shape, got %r" % (sorted(row),))
        dsh_row = next(row for row in clients if row["client"] == "dsh")
        self.assertEqual(int(dsh_row["capacity"]), 3)
        self.assertEqual(int(dsh_row["agents"]), 2)
        self.assertEqual(int(dsh_row["active"]), 1,
                         msg="CONTRACT §13 A18.2: stale agents are inactive for capacity")
        self.assertEqual(int(dsh_row["slots_free"]), 2)
        self.assertEqual(helpers.read_project(self.home, project_id).get("version"),
                         project_before.get("version"),
                         msg="CONTRACT §13 A18.2: swarm.py agents is read-only")

    # -- 7. enter client_capacity ------------------------------------------------------
    def test_enter_client_capacity_matches_config(self):
        helpers.require_a18("client_capacity")
        self._write_config(max_agents_per_client=3, agent_stale_seconds=900)
        coord = self.enter_ok("--goal-text", self.GOAL, "--capabilities", self.CAPS,
                              agent="A-dsh-cc", client="dsh")
        project_id = helpers.find_first_key(coord, "project_id")
        self.project = project_id
        capacity = self._client_capacity(coord)
        self.assertEqual(set(capacity.keys()), {"client", "capacity", "active_agents", "slots_free"})
        self.assertEqual(capacity.get("client"), "dsh")
        self.assertEqual(int(capacity["capacity"]), 3)
        self.assertEqual(int(capacity["active_agents"]), 1)
        self.assertEqual(int(capacity["slots_free"]), 2)

        worker = self.enter_role(agent="A-dsh-cc-w1", client="dsh", parent="A-dsh-cc")
        capacity_worker = self._client_capacity(worker)
        self.assertEqual(int(capacity_worker["active_agents"]), 2)
        self.assertEqual(int(capacity_worker["slots_free"]), 1)

        other = self.enter_ok("--goal-text", self.GOAL, "--capabilities", self.CAPS,
                              agent="A-zcode-cc", client="zcode")
        capacity_other = self._client_capacity(other)
        self.assertEqual(capacity_other.get("client"), "zcode")
        self.assertEqual(int(capacity_other["capacity"]), 3)
        self.assertEqual(int(capacity_other["active_agents"]), 1)
        self.assertEqual(int(capacity_other["slots_free"]), 2)


# ======================================================================================
# source hygiene (CONTRACT §0.1, §12)
# ======================================================================================

class SourceHygieneTests(unittest.TestCase):
    def test_scripts_are_stdlib_only_and_clean(self):
        scripts = sorted(helpers.SCRIPTS_DIR.glob("*.py"))
        if not scripts:
            raise unittest.SkipTest("blocked: scripts/*.py missing (engine not finished yet)")
        forbidden = re.compile(r"^\s*(?:import|from)\s+(yaml|jsonschema|requests|numpy|pandas)\b", re.MULTILINE)
        for path in scripts:
            with self.subTest(script=path.name):
                raw = path.read_bytes()
                self.assertFalse(raw.startswith(b"\xef\xbb\xbf"),
                                 msg="CONTRACT §12: %s must be UTF-8 without BOM" % path.name)
                source = raw.decode("utf-8")
                self.assertNotIn("\t", source, msg="CONTRACT §12: %s contains a tab character" % path.name)
                self.assertEqual(forbidden.findall(source), [],
                                 msg="CONTRACT §0.1/§12: %s imports a third-party package" % path.name)
                compile(source, str(path), "exec")  # syntax check only; no import side effects


if __name__ == "__main__":
    unittest.main(verbosity=2)
