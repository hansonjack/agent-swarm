"""v1.10 goal identity: the same product described with different text must
join one project instead of spawning a second empty project.

Real incident: three entries describing product ``06110102`` created three
project ids (P-goal-73c..., P-goal-e9dd..., P-goal-8190...) because the short
task line and the full directory prompt only share a numeric product code.

Run from the skill root:

    python -m unittest discover -s tests -p "test_goal_identity.py" -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

try:
    import helpers
except ImportError:  # pragma: no cover
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import helpers


LONG_GOAL = (
    "06110102折叠沙发床小户型客厅两用2026新款多功能卧室公寓出租房懒人沙发 "
    "根据这个目录素材做视频，要先处理图片，因为图片是截图的，左上角有返回图标，"
    "右下角有数量，需要裁剪掉。做完视频后，给人工检查，若检查通过，"
    "则使用 spreado 发布到抖音，要表明含有AI内容"
)
SHORT_GOAL = "06110102折叠沙发床抖音带货视频"
SHORT_GOAL_WITH_LABEL = "P005 折叠沙发床 06110102 抖音带货视频"
OTHER_CODE_GOAL = "07000000折叠沙发床抖音带货视频"


class GoalIdentityUnitTests(helpers.SwarmTestCase):
    def setUp(self):
        super().setUp()
        self.lib = helpers.require_swarmlib()

    def test_product_codes_extract_and_ignore_years(self):
        self.assertIn("06110102", self.lib.goal_product_codes(LONG_GOAL))
        self.assertNotIn("2026", self.lib.goal_product_codes(LONG_GOAL),
                         msg="4-digit years are not product codes")

    def test_goal_code_match_accepts_variants(self):
        shared, containment = self.lib.goal_code_match(LONG_GOAL, SHORT_GOAL)
        self.assertIn("06110102", shared)
        self.assertGreaterEqual(containment, 0.5)
        shared2, _ = self.lib.goal_code_match(LONG_GOAL, SHORT_GOAL_WITH_LABEL)
        self.assertIn("06110102", shared2)

    def test_goal_code_match_rejects_other_code_and_generic_goals(self):
        shared, _ = self.lib.goal_code_match(LONG_GOAL, OTHER_CODE_GOAL)
        self.assertEqual(shared, set())
        shared2, _ = self.lib.goal_code_match(LONG_GOAL, "做个抖音带货视频")
        self.assertEqual(shared2, set())
        shared3, _ = self.lib.goal_code_match(LONG_GOAL, "帮我发布一个视频")
        self.assertEqual(shared3, set())


class GoalIdentityEntryTests(helpers.SwarmTestCase):
    def setUp(self):
        super().setUp()
        self.project = None
        self.assert_ok(self.cli("init_swarm.py", "init", project=False), "init_swarm")

    def enter(self, goal_text, agent="A-client-01"):
        return self.cli("discover_project.py", "enter", "--goal-text", goal_text,
                        "--agent", agent, "--client", "other",
                        "--capabilities", "implementation,testing",
                        project=False)

    def test_short_variants_join_the_long_project(self):
        first = self.assert_ok(self.enter(LONG_GOAL), "discover_project")
        project_id = first["data"]["project_id"]
        self.assertRegex(project_id, helpers.GOAL_PROJECT_ID_RE)
        for goal in (SHORT_GOAL, SHORT_GOAL_WITH_LABEL):
            body = self.assert_ok(self.enter(goal), "discover_project")
            self.assertEqual(body["data"]["project_id"], project_id,
                             msg="the same product must reuse one project id")
            self.assertEqual(body["data"]["matched_by"], "goal_code")
            self.assertEqual(body["data"]["action"], "joined")

    def test_other_product_code_creates_a_new_project(self):
        first = self.assert_ok(self.enter(LONG_GOAL), "discover_project")
        second = self.assert_ok(self.enter(OTHER_CODE_GOAL), "discover_project")
        self.assertNotEqual(second["data"]["project_id"],
                            first["data"]["project_id"],
                            msg="a different product code must not be merged")

    def test_duplicates_flags_shared_product_code(self):
        # Simulate pre-existing duplicates (created before v1.10) with explicit
        # create calls, then assert the detector reports the pair.
        for name, goal in (("Canonical", LONG_GOAL), ("Duplicate", SHORT_GOAL)):
            self.assert_ok(
                self.cli("discover_project.py", "create", "--name", name,
                         "--goal-statement", goal, "--agent", "A-client-01",
                         "--client", "other", "--force-new", project=False),
                "discover_project")
        body = self.assert_ok(self.cli("swarm.py", "duplicates", project=False),
                              "swarm")
        groups = body["data"]["groups"]
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]["projects"]), 2)


if __name__ == "__main__":  # pragma: no cover
    unittest.main(verbosity=2)
