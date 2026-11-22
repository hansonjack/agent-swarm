"""v1.12 pre-planning election / platform / vote / integration tests.

The legacy suite runs with AGENT_SWARM_ELECTION=off (see helpers.subprocess_env);
these tests opt in explicitly and use a tiny campaign window. Time is advanced by
calling election.tick(..., now=...) in-process, so no test sleeps.
"""

from __future__ import annotations

import datetime
import json
import os
import pathlib
import sys
import tempfile
import unittest

try:
    import helpers
except ImportError:  # direct `python tests/test_election.py`
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
    import helpers

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import swarmlib as lib
import election


def _events(pdir):
    rows = []
    for path in sorted((pdir / "board" / "events").glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
    return rows


class ElectionTests(helpers.SwarmTestCase):
    def setUp(self):
        super().setUp()
        self.assert_ok(self.cli("init_swarm.py", "init", project=False), "init_swarm")
        config = json.loads((self.home / "swarm.config.json").read_text(encoding="utf-8"))
        config.setdefault("defaults", {})["election"] = {
            "mode": "on",
            "campaign_window_seconds": 10,
            "vote_window_seconds": 10,
            "max_rounds": 3,
            "activity_window_seconds": 60,
        }
        (self.home / "swarm.config.json").write_text(
            json.dumps(config, ensure_ascii=False), encoding="utf-8")
        self.env = {"AGENT_SWARM_ELECTION": "on"}
        self.project = None

    # -- helpers -----------------------------------------------------------------
    def election_cli(self, script, *args, **kwargs):
        kwargs.setdefault("env", self.env)
        return self.cli(script, *args, **kwargs)

    def ok(self, result, script):
        return self.assert_ok(result, script)

    def enter(self, goal, agent, client):
        body = self.ok(self.election_cli(
            "discover_project.py", "enter", "--goal-text", goal,
            agent=agent, client=client, project=False,
            home=self.home), "discover_project")
        self.project = body["data"]["project_id"]
        return body["data"]

    def write_platform(self, client, agent, title):
        now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        doc = {
            "platform_id": client,
            "round": 1,
            "author_agent": agent,
            "author_client": client,
            "version": 1,
            "updated_at": now,
            "goal_refinement": {
                "outcomes": [title],
                "deliverables": ["out.txt"],
                "acceptance_criteria": ["out.txt exists"],
                "constraints": [],
                "risks": [{"risk": "none", "mitigation": "smoke"}],
            },
            "tasks": [{
                "draft_id": "D1", "title": title, "type": "implementation",
                "objective": "write out.txt", "inputs": [], "outputs": ["out.txt"],
                "dependencies": [], "acceptance_criteria": ["out.txt exists"],
                "required_capabilities": ["implementation"], "estimated_cost": 1,
                "priority": 50, "risk_level": "low",
            }],
            "rationale": "platform %s" % client,
            "capabilities": ["implementation"],
            "assumptions": [], "non_goals": [],
        }
        path = self.home / ("platform-%s.json" % client)
        path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        return path

    def tick(self, seconds):
        pdir = lib.project_dir(self.home, self.project)
        project = lib.read_json(lib.project_json_path(pdir))
        now = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=seconds)
        return election.tick(pdir, project, "A-test-01", "other", "",
                             lib.load_config(self.home), now=now)

    def phase(self):
        project = lib.load_project(self.home, self.project)
        return election.phase(project)

    # -- tests -------------------------------------------------------------------
    def test_campaign_blocks_task_creation(self):
        data = self.enter("election gate", "A-dsh-host", "dsh")
        self.assertEqual(data["wait_status"], "campaign")
        draft = {
            "title": "must not exist", "type": "implementation",
            "objective": "blocked during campaign",
            "inputs": [], "outputs": ["out.txt"], "dependencies": [],
            "acceptance_criteria": ["never"],
            "required_capabilities": ["implementation"],
            "estimated_cost": 1, "priority": 50, "risk_level": "low",
        }
        path = self.home / "task-during-campaign.json"
        path.write_text(json.dumps(draft), encoding="utf-8")
        result = self.election_cli(
            "validate_task.py", "create", "--file", str(path), "--ready",
            agent="A-dsh-host", client="dsh", project=self.project)
        body = self.assert_failure(result, code="ELECTION_IN_PROGRESS",
                                   exit_code=3)
        self.assertEqual(body["error"]["details"]["phase"], "campaign")

    def test_vote_integrate_and_claim(self):
        goal = "two client election"
        a = self.enter(goal, "A-dsh-host", "dsh")
        a["wait_status"] == "campaign"
        self.ok(self.election_cli(
            "swarm.py", "election", "platform", "--file",
            str(self.write_platform("dsh", "A-dsh-host", "dsh plan")),
            agent="A-dsh-host", client="dsh", project=self.project), "swarm")
        self.ok(self.election_cli(
            "discover_project.py", "enter", "--goal-text", goal,
            agent="A-zcode-host", client="zcode", project=self.project), "discover_project")
        self.ok(self.election_cli(
            "swarm.py", "election", "platform", "--file",
            str(self.write_platform("zcode", "A-zcode-host", "zcode plan")),
            agent="A-zcode-host", client="zcode", project=self.project), "swarm")

        self.tick(12)
        self.assertEqual(self.phase(), "vote")
        self.ok(self.election_cli(
            "swarm.py", "election", "vote", "--for", "zcode", "--reason", "better",
            agent="A-dsh-host", client="dsh", project=self.project), "swarm")
        duplicate = self.election_cli(
            "swarm.py", "election", "vote", "--for", "dsh", "--reason", "double",
            agent="A-dsh-host", client="dsh", project=self.project)
        self.assert_failure(duplicate, code="ELECTION_NOT_ELIGIBLE")
        self.ok(self.election_cli(
            "swarm.py", "election", "vote", "--for", "zcode", "--reason", "better",
            agent="A-zcode-host", client="zcode", project=self.project), "swarm")
        self.tick(40)
        self.assertEqual(self.phase(), "integrating")
        project = lib.load_project(self.home, self.project)
        self.assertEqual(project["planner_client"], "zcode")
        self.assertEqual(project["planner"], "A-zcode-host")

        # elected planner gets the planning lease and may create the first task
        body = self.ok(self.election_cli(
            "discover_project.py", "enter", "--goal-text", goal,
            agent="A-zcode-host", client="zcode", project=self.project), "discover_project")
        self.assertTrue(body["data"]["needs_plan"])
        task = {
            "title": "integrated task", "type": "implementation",
            "objective": "write out.txt", "inputs": [], "outputs": ["out.txt"],
            "dependencies": [], "acceptance_criteria": ["out.txt exists"],
            "required_capabilities": ["implementation"],
            "estimated_cost": 1, "priority": 50, "risk_level": "low",
        }
        tpath = self.home / "task.json"
        tpath.write_text(json.dumps(task), encoding="utf-8")
        self.ok(self.election_cli(
            "validate_task.py", "create", "--file", str(tpath), "--ready",
            agent="A-zcode-host", client="zcode", project=self.project), "validate_task")
        self.ok(self.election_cli(
            "swarm.py", "election", "finish", "--sources", "dsh,zcode",
            agent="A-zcode-host", client="zcode", project=self.project), "swarm")
        self.assertEqual(self.phase(), "execution")
        status = self.ok(self.election_cli(
            "swarm.py", "election", "status", project=self.project), "swarm")
        self.assertEqual(status["data"]["phase"], "execution")
        self.assertEqual(status["data"]["plan_sources"], ["dsh", "zcode"])

    def test_staggered_entry_after_deadline_has_no_vote(self):
        goal = "staggered election"
        self.enter(goal, "A-dsh-host", "dsh")
        self.write_platform("dsh", "A-dsh-host", "dsh plan")
        self.ok(self.election_cli(
            "swarm.py", "election", "platform", "--file",
            str(self.home / "platform-dsh.json"),
            agent="A-dsh-host", client="dsh", project=self.project), "swarm")
        self.tick(12)  # campaign window passed; only one platform -> acclaim
        self.assertEqual(self.phase(), "integrating")
        late = self.ok(self.election_cli(
            "discover_project.py", "enter", "--goal-text", goal,
            agent="A-zcode-host", client="zcode", project=self.project), "discover_project")
        self.assertEqual(late["data"]["wait_status"], "integrating")
        self.assertFalse(late["data"]["needs_plan"])

    def test_quorum_blocks_seal_until_two_thirds_arrive(self):
        """应到 3 个客户端 → 需要 3 个**参选者**（交了 platform）才能封盘。

        回归两件事：① 以前 120s 窗口一到就单候选 acclaim 封盘；② 更早的版本按
        「入群人数」算法定人数，实测分发后 3 个客户端都入了群却一份方案没交，
        到点照样封盘 —— 入群 ≠ 参选，必须按 platform 计。
        """
        goal = "quorum election"
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        (self.home / "dispatch").mkdir(parents=True, exist_ok=True)
        (self.home / "dispatch" / "latest.json").write_text(json.dumps({
            "dispatches": [{
                "trace": "T-quorum", "goal": goal,
                "clients": ["dsh", "zcode", "pi"], "created_at": stamp,
            }],
        }), encoding="utf-8")

        self.enter(goal, "A-dsh-host", "dsh")
        pdir = lib.project_dir(self.home, self.project)
        doc = election.read_election(pdir, 1)
        self.assertEqual(doc.get("quorum"), 3)
        self.assertEqual(sorted(doc.get("expected_clients") or []), ["dsh", "pi", "zcode"])
        # 竞选窗口自适应：3 个应到 → max(10, 30*3)=90s（串行派发+CLI 冷启动需要时间）
        self.assertEqual(doc.get("campaign_window_seconds"), 90)

        # 三个人全到场，但只有 dsh 交了方案 → 参选者 1/3，不够
        self.write_platform("dsh", "A-dsh-host", "dsh plan")
        self.ok(self.election_cli(
            "swarm.py", "election", "platform", "--file",
            str(self.home / "platform-dsh.json"),
            agent="A-dsh-host", client="dsh", project=self.project), "swarm")
        self.enter(goal, "A-zcode-host", "zcode")
        self.enter(goal, "A-pi-host", "pi")
        self.tick(11)
        self.assertEqual(self.phase(), "campaign", "三个人到场但只有 1 份方案，不能封盘")
        # 自适应窗口 90s：到点后进入 quorum 等待（发出 election.waiting），而不是立刻封盘
        self.tick(95)
        self.assertEqual(self.phase(), "campaign")
        self.assertIn("election.waiting", [item.get("type") for item in _events(pdir)])

        # zcode、pi 也交方案 → 3/3 参选者到齐，允许封盘
        for client, agent in (("zcode", "A-zcode-host"), ("pi", "A-pi-host")):
            self.write_platform(client, agent, "%s plan" % client)
            self.ok(self.election_cli(
                "swarm.py", "election", "platform", "--file",
                str(self.home / ("platform-%s.json" % client)),
                agent=agent, client=client, project=self.project), "swarm")
        # 窗口已自适应为 90s：一次跨过竞选+投票窗口即可封盘
        self.tick(200)
        self.assertEqual(self.phase(), "integrating")

        result = election.read_result(pdir, 1)
        self.assertNotEqual(result.get("method"), "fallback")
        self.assertEqual(len(result.get("tally") or {}), 3)
        events = []
        for path in sorted((pdir / "board" / "events").glob("*.jsonl")):
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    events.append(json.loads(line))
        types = [item.get("type") for item in events]
        self.assertIn("election.waiting", types)
        self.assertIn("election.sealed", types)
        self.assertNotIn("election.quorum_failed", types)
        self.assertNotIn("election.acclaimed", types)

        # 重选举轮必须继承应到名单/法定人数，不能退回「先到先封盘」
        self.tick(400)
        self.assertEqual(self.phase(), "campaign")
        doc2 = election.read_election(pdir, 2)
        self.assertEqual(doc2.get("quorum"), 3)
        self.assertEqual(sorted(doc2.get("expected_clients") or []), ["dsh", "pi", "zcode"])

    def test_roster_failed_shrinks_quorum(self):
        """派发失败的客户端要从应到名单剔除：否则 quorum 永远够不到（实盘 7 应到里 2 个失败）。"""
        goal = "roster failed shrink"
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        (self.home / "dispatch").mkdir(parents=True, exist_ok=True)
        (self.home / "dispatch" / "latest.json").write_text(json.dumps({
            "dispatches": [{
                "trace": "T-shrink", "goal": goal,
                "clients": ["dsh", "zcode", "pi"], "failed": ["pi"], "created_at": stamp,
            }],
        }), encoding="utf-8")
        self.enter(goal, "A-dsh-host", "dsh")
        pdir = lib.project_dir(self.home, self.project)
        doc = election.read_election(pdir, 1)
        self.assertEqual(sorted(doc.get("expected_clients") or []), ["dsh", "zcode"])
        self.assertEqual(doc.get("quorum"), 2)
        # 2 个参选者到齐即可封盘（pi 不在应到名单里）
        for client, agent in (("dsh", "A-dsh-host"), ("zcode", "A-zcode-host")):
            if client == "zcode":
                self.enter(goal, agent, client)
            self.write_platform(client, agent, client + " plan")
            self.ok(self.election_cli(
                "swarm.py", "election", "platform", "--file",
                str(self.home / ("platform-%s.json" % client)),
                agent=agent, client=client, project=self.project), "swarm")
        self.tick(200)
        self.assertEqual(self.phase(), "integrating")

    def test_redispatch_revives_aborted_empty_project(self):
        """重新分发同一 goal = 自动复活空项目：enter 恢复 active 并开新一轮选举。"""
        goal = "revive on redispatch"
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        (self.home / "dispatch").mkdir(parents=True, exist_ok=True)
        (self.home / "dispatch" / "latest.json").write_text(json.dumps({
            "dispatches": [{
                "trace": "T-revive", "goal": goal,
                "clients": ["dsh", "zcode", "pi"], "created_at": stamp,
            }],
        }), encoding="utf-8")
        self.enter(goal, "A-dsh-host", "dsh")
        self.tick(901)
        self.assertEqual(self.phase(), "aborted")

        # 重新分发（同一 goal、新的应到名单）→ 复活并开 round 2
        stamp2 = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        (self.home / "dispatch" / "latest.json").write_text(json.dumps({
            "dispatches": [{
                "trace": "T-revive-2", "goal": goal,
                "clients": ["dsh", "zcode"], "created_at": stamp2,
            }],
        }), encoding="utf-8")
        data = self.enter(goal, "A-zcode-host", "zcode")
        self.assertNotEqual(data.get("wait_status"), "project_aborted")
        project = lib.load_project(self.home, self.project)
        self.assertEqual(project.get("status"), "active")
        doc2 = election.read_election(lib.project_dir(self.home, self.project), 2)
        self.assertEqual(doc2.get("phase"), "campaign")
        # round 2 用新的应到名单（2 人 → quorum 2）
        self.assertEqual(sorted(doc2.get("expected_clients") or []), ["dsh", "zcode"])
        self.assertEqual(doc2.get("quorum"), 2)

    def test_abort_blocks_work_until_force_resume(self):
        """aborted 项目必须硬门禁：enter/建任务被拒；恢复必须 --force。"""
        goal = "abort enforcement"
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        (self.home / "dispatch").mkdir(parents=True, exist_ok=True)
        (self.home / "dispatch" / "latest.json").write_text(json.dumps({
            "dispatches": [{
                "trace": "T-abort", "goal": goal,
                "clients": ["dsh", "zcode", "pi"], "created_at": stamp,
            }],
        }), encoding="utf-8")
        self.enter(goal, "A-dsh-host", "dsh")
        self.tick(901)
        self.assertEqual(self.phase(), "aborted")

        # 1) aborted 项目上建任务被硬拒（PROJECT_ABORTED）
        draft = self.write_json(self.home / "draft-abort.json", {
            "title": "should be blocked", "type": "operations",
            "objective": "blocked by aborted project",
            "outputs": ["artifacts/blocked.md"],
            "acceptance_criteria": ["never created"],
            "required_capabilities": ["operations"],
        })
        created = self.cli("validate_task.py", "create", "--file", str(draft),
                           agent="A-dsh-host", project=self.project)
        self.assertEqual(created.returncode, lib.EXIT_CONFLICT)
        self.assertEqual(created.parse()["error"]["code"], "PROJECT_ABORTED")
        # 2) 普通恢复被拒；必须 --force（恢复后选举相位复位为 off）
        refused = self.cli("discover_project.py", "update", "--status", "active",
                           "--reason", "try resume", agent="A-dsh-host",
                           project=self.project)
        self.assertEqual(refused.returncode, lib.EXIT_CONFLICT)
        resumed = self.cli("discover_project.py", "update", "--status", "active",
                           "--reason", "user resume", "--force",
                           agent="A-dsh-host", project=self.project)
        self.ok(resumed, "discover_project")
        project = lib.load_project(self.home, self.project)
        self.assertEqual(election.phase(project), election.PHASE_OFF)
        # 3) 空项目（无任务无 planner）的重新分发走的是「自动复活开新一轮」，
        #    见 test_redispatch_revives_aborted_empty_project。
        entry = self.enter(goal, "A-dsh-host", "dsh")
        self.assertNotEqual(entry.get("wait_status"), "project_aborted")

    def test_quorum_timeout_stops_project(self):
        """等满上限（15 分钟）仍不足 >2/3：终止项目并报错，绝不降级封盘。"""
        goal = "quorum timeout"
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        (self.home / "dispatch").mkdir(parents=True, exist_ok=True)
        (self.home / "dispatch" / "latest.json").write_text(json.dumps({
            "dispatches": [{
                "trace": "T-quorum-timeout", "goal": goal,
                "clients": ["dsh", "zcode", "pi"], "created_at": stamp,
            }],
        }), encoding="utf-8")

        self.enter(goal, "A-dsh-host", "dsh")
        self.assertEqual(self.phase(), "campaign")

        self.tick(901)  # 超过 campaign_max_seconds(900) 仍只有 1/3 到场
        self.assertEqual(self.phase(), "aborted")

        project = lib.load_project(self.home, self.project)
        self.assertEqual(project.get("status"), "paused")
        self.assertIn("quorum", str(project.get("paused_reason") or ""))
        self.assertEqual(election.wait_status(project), "quorum_failed")

        pdir = lib.project_dir(self.home, self.project)
        doc = election.read_election(pdir, 1)
        self.assertEqual(doc.get("abort_reason"), "QUORUM_NOT_REACHED")

        events = []
        for path in sorted((pdir / "board" / "events").glob("*.jsonl")):
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    events.append(json.loads(line))
        types = [item.get("type") for item in events]
        self.assertIn("election.quorum_failed", types)
        self.assertNotIn("election.sealed", types)
        self.assertNotIn("election.acclaimed", types)

    def test_planner_grace_prevents_immediate_reelect(self):
        """封盘后 planner 客户端失活时，宽限期内不能立刻重选举。

        回归：实测封盘 36s 就重选举，抢在宿主唤醒（90s）之前把 planner 清掉，
        于是没人整合、任务永远建不出来。
        """
        goal = "planner grace"
        self.enter(goal, "A-dsh-host", "dsh")
        self.write_platform("dsh", "A-dsh-host", "dsh plan")
        self.ok(self.election_cli(
            "swarm.py", "election", "platform", "--file",
            str(self.home / "platform-dsh.json"),
            agent="A-dsh-host", client="dsh", project=self.project), "swarm")
        self.tick(11)
        self.assertEqual(self.phase(), "integrating")

        # planner 已失活（活动窗口 60s），但仍在封盘宽限期（180s）内 → 不重选举
        self.tick(120)
        self.assertEqual(self.phase(), "integrating")
        # 超过宽限期 → 允许重选举
        self.tick(300)
        self.assertEqual(self.phase(), "campaign")

    def test_client_alias_collapses_to_single_candidate(self):
        """claude_code / claude-code 必须落到同一个 platform/ballot 文件与候选。

        回归：实测同一客户端用两种写法提交，计票里出现 claude-code 与 claude_code
        两个人（tally 各算一票），投票人也能重复投。
        """
        pdir = lib.project_dir(self.home, 'P-alias-abc123')
        self.assertEqual(election.platform_id_for({}, 'claude_code'),
                         election.platform_id_for({}, 'claude-code'))
        self.assertEqual(election.ballot_path(pdir, 1, 'claude_code').name,
                         election.ballot_path(pdir, 1, 'claude-code').name)
        self.assertEqual(election.canonical_client('claude_code'), 'claude-code')
        self.assertEqual(election.canonical_client('agy'), 'agy')

    def test_vote_requires_reason(self):
        """投票必须带理由：实测 3 张票理由全空，面板「理由」列全空、没法审计。"""
        goal = "vote reason"
        self.enter(goal, "A-dsh-host", "dsh")
        self.write_platform("dsh", "A-dsh-host", "dsh plan")
        self.ok(self.election_cli(
            "swarm.py", "election", "platform", "--file",
            str(self.home / "platform-dsh.json"),
            agent="A-dsh-host", client="dsh", project=self.project), "swarm")
        # 需要至少两个参选者才会进入投票环节（单候选直接封盘）
        self.enter(goal, "A-zcode-host", "zcode")
        self.write_platform("zcode", "A-zcode-host", "zcode plan")
        self.ok(self.election_cli(
            "swarm.py", "election", "platform", "--file",
            str(self.home / "platform-zcode.json"),
            agent="A-zcode-host", client="zcode", project=self.project), "swarm")
        self.tick(11)
        self.assertEqual(self.phase(), "vote")
        empty = self.election_cli(
            "swarm.py", "election", "vote", "--for", "dsh", "--reason", "",
            agent="A-dsh-host", client="dsh", project=self.project)
        self.assertNotEqual(empty.returncode, 0, "empty reason must be rejected")
        ok = self.ok(self.election_cli(
            "swarm.py", "election", "vote", "--for", "dsh", "--reason", "自己最懂这活",
            agent="A-dsh-host", client="dsh", project=self.project), "swarm")
        ballot = lib.read_json(
            election.ballot_path(lib.project_dir(self.home, self.project), 1, 'dsh'))
        self.assertTrue(str(ballot.get("reason") or "").strip())

    def test_vote_window_waits_for_missing_voters(self):
        """投票窗口只有 10s，但仍有参选者没投 → 顺延到 vote_max_seconds，别急着 metrics 封盘。

        回归：实测 30s 窗口内没人回来投票，0 票直接按 metrics 封盘，面板「投票」全空。
        """
        goal = "vote window"
        self.enter(goal, "A-dsh-host", "dsh")
        self.enter(goal, "A-zcode-host", "zcode")
        for client, agent in (("dsh", "A-dsh-host"), ("zcode", "A-zcode-host")):
            self.write_platform(client, agent, "%s plan" % client)
            self.ok(self.election_cli(
                "swarm.py", "election", "platform", "--file",
                str(self.home / ("platform-%s.json" % client)),
                agent=agent, client=client, project=self.project), "swarm")
        self.tick(11)
        self.assertEqual(self.phase(), "vote")
        pdir = lib.project_dir(self.home, self.project)
        doc = election.read_election(pdir, 1)
        self.assertIsNotNone(doc.get("vote_hard_deadline"))

        # 只投 1 票，窗口过期 → 仍在 vote（等第 2 票）
        self.ok(self.election_cli(
            "swarm.py", "election", "vote", "--for", "dsh", "--reason", "先投一票看是否延期",
            agent="A-dsh-host", client="dsh", project=self.project), "swarm")
        self.tick(20)
        self.assertEqual(self.phase(), "vote")
        # 超过硬上限 → 允许封盘
        self.tick(400)
        self.assertEqual(self.phase(), "integrating")

    def test_score_weights_come_from_policy(self):
        """评分权重可由配置（defaults.election.score_weights）调整，并进入封盘评分。"""
        pol = election.policy({"defaults": {"election": {"score_weights": {
            "outcomes": 40, "acceptance": 0, "task_count": 0,
            "atomic": 0, "deps": 0, "risks": 0, "rationale": 0,
        }}}})
        self.assertEqual(pol["score_weights"]["outcomes"], 40)
        self.assertEqual(pol["score_weights"]["acceptance"], 0)
        doc = {"goal_refinement": {"outcomes": ["a"], "acceptance_criteria": ["b"]},
               "tasks": [{"title": "t", "outputs": ["x"]}], "rationale": "r"}
        custom = election.score_breakdown(doc, pol["score_weights"])
        self.assertEqual(custom["parts"][0]["max"], 40)     # outcomes 权重
        self.assertEqual(custom["total"], 40)               # 只有 outcomes 得分
        self.assertEqual(custom["weights"]["outcomes"], 40)
        # 越界/非法值：clamp 到 0..50；全 0 回退默认
        clamped = election.normalize_score_weights({"outcomes": 999, "acceptance": -5})
        self.assertEqual(clamped["outcomes"], 50)
        self.assertEqual(clamped["acceptance"], 0)
        # 全部为 0 时回退默认（否则总分恒为 0，metrics 退化成永远按 client 名排序）
        zeros = {key: 0 for key in election.SCORE_WEIGHT_KEYS}
        self.assertEqual(election.normalize_score_weights(zeros),
                         election.DEFAULT_SCORE_WEIGHTS)

    def test_metrics_seal_records_score_breakdown(self):
        """metrics 决胜时必须把评分明细冻结进 result.json（面板要能解释凭什么是它）。"""
        goal = "metrics detail"
        self.enter(goal, "A-dsh-host", "dsh")
        self.enter(goal, "A-zcode-host", "zcode")
        for client, agent in (("dsh", "A-dsh-host"), ("zcode", "A-zcode-host")):
            self.write_platform(client, agent, "%s plan" % client)
            self.ok(self.election_cli(
                "swarm.py", "election", "platform", "--file",
                str(self.home / ("platform-%s.json" % client)),
                agent=agent, client=client, project=self.project), "swarm")
        self.tick(11)
        self.assertEqual(self.phase(), "vote")
        # 没人投票 + 超过硬上限 → 按 metrics 封盘
        self.tick(400)
        self.assertEqual(self.phase(), "integrating")
        pdir = lib.project_dir(self.home, self.project)
        result = lib.read_json(election.result_path(pdir, 1))
        self.assertEqual(result.get("method"), "metrics")
        scores = result.get("scores") or {}
        self.assertEqual(set(scores), {"dsh", "zcode"})
        for client, detail in scores.items():
            total = detail.get("total")
            parts = detail.get("parts") or []
            self.assertTrue(parts, "%s 缺分项" % client)
            self.assertAlmostEqual(
                round(sum(part["points"] for part in parts), 3), total, places=3,
                msg="%s 分项求和必须等于总分" % client)
            for part in parts:
                self.assertLessEqual(part["points"], part["max"])

    def test_reelect_when_planner_client_stale(self):
        goal = "reelect election"
        self.enter(goal, "A-dsh-host", "dsh")
        self.write_platform("dsh", "A-dsh-host", "dsh plan")
        self.ok(self.election_cli(
            "swarm.py", "election", "platform", "--file",
            str(self.home / "platform-dsh.json"),
            agent="A-dsh-host", client="dsh", project=self.project), "swarm")
        self.tick(12)
        self.assertEqual(self.phase(), "integrating")
        # Activity window is 60s; jump beyond it. Re-election starts round 2 and
        # inherits the existing platform instead of waiting for a new one.
        self.tick(400)
        self.assertEqual(self.phase(), "campaign")
        election_doc = election.read_election(
            lib.project_dir(self.home, self.project), 2)
        self.assertEqual(election_doc["round"], 2)
        self.assertEqual(election_doc["inherited_from"], 1)
        self.assertEqual(len(election.read_platforms(
            lib.project_dir(self.home, self.project), 2)), 1)

    def test_no_election_flag_keeps_legacy_planner(self):
        body = self.ok(self.election_cli(
            "discover_project.py", "enter", "--goal-text", "legacy opt out",
            "--no-election", agent="A-dsh-host", client="dsh",
            project=False, home=self.home), "discover_project")
        data = body["data"]
        self.assertFalse(data["election"]["enabled"])
        self.assertTrue(data["needs_plan"])
        project = lib.load_project(self.home, data["project_id"])
        self.assertEqual((project.get("policy") or {}).get("election", {}).get("mode"),
                         "off")

    def test_planner_transfers_gate_claim(self):
        goal = "gate transfer"
        self.enter(goal, "A-dsh-host", "dsh")
        self.tick(12)  # fallback planner dsh
        self.ok(self.election_cli(
            "discover_project.py", "enter", "--goal-text", goal,
            agent="A-zcode-host", client="zcode", project=self.project), "discover_project")
        pdir = lib.project_dir(self.home, self.project)
        task = {
            "task_id": "T-901", "project_id": self.project, "title": "gate transfer",
            "type": "implementation", "status": "needs_approval",
            "objective": "ask the user", "inputs": [], "outputs": [],
            "dependencies": [], "acceptance_criteria": ["approved"],
            "required_capabilities": [], "estimated_cost": 0, "priority": 50,
            "risk_level": "low", "claim": None, "result": None,
            "created_by": "A-dsh-host", "created_at": lib.ts_str(),
            "updated_at": lib.ts_str(), "version": 1,
        }
        lib.write_json(lib.task_path(pdir, "T-901"), task)
        now = lib.ts_str()
        claim = {
            "task_id": "T-901", "project_id": self.project, "claim_seq": 1,
            "agent_id": "A-zcode-host", "agent_name": "A-zcode-host",
            "client": "zcode", "session_id": "", "claimed_at": now,
            "lease_until": lib.ts_add(now, 300), "renewed_at": now,
            "fencing_token": "fence-1", "status": "active", "takeover_of": None,
            "release_reason": None, "version": 1,
        }
        lib.write_json(lib.claim_path(pdir, "T-901"), claim)
        result = self.ok(self.election_cli(
            "claim_task.py", "transfer-gate", "--task", "T-901",
            "--reason", "planner must ask the user",
            agent="A-dsh-host", client="dsh", project=self.project), "claim_task")
        self.assertEqual(result["data"]["from_agent"], "A-zcode-host")
        self.assertEqual(result["data"]["to_agent"], "A-dsh-host")

    def test_attention_routing_blocks_non_planner_gate(self):
        goal = "attention routing"
        self.enter(goal, "A-dsh-host", "dsh")
        self.tick(12)  # no platform -> fallback planner created_by
        project = lib.load_project(self.home, self.project)
        self.assertEqual(project.get("planner_client"), "dsh")
        # Create a needs_approval gate directly through the library (validated).
        pdir = lib.project_dir(self.home, self.project)
        task = {
            "task_id": "T-900", "project_id": self.project, "title": "gate",
            "type": "implementation", "status": "needs_approval",
            "objective": "ask the user", "inputs": [], "outputs": [],
            "dependencies": [], "acceptance_criteria": ["approved"],
            "required_capabilities": [], "estimated_cost": 0, "priority": 50,
            "risk_level": "low", "claim": None, "result": None,
            "created_by": "A-dsh-host", "created_at": lib.ts_str(),
            "updated_at": lib.ts_str(), "version": 1,
        }
        lib.write_json(lib.task_path(pdir, "T-900"), task)
        result = self.election_cli(
            "claim_task.py", "claim", "--task", "T-900",
            agent="A-zcode-host", client="zcode", project=self.project)
        self.assert_failure(result, code="ATTENTION_NOT_ROUTED", exit_code=5)


if __name__ == "__main__":
    unittest.main()
