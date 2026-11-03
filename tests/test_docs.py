"""Documentation drift tests (v1.10, borrowed from dsh-superagent's
``tests/docs.spec.ts`` / ``tests/model-surface.spec.ts`` idea).

Everything a reader of SKILL.md / README / protocols / reference / worker
templates copies into a terminal must actually exist: the script, the
subcommand and every ``--flag``. Numeric claims in README ("N tests",
"N schemas", "N modules") must match reality, so the next count bump cannot
leave the docs behind (that is exactly how "11 schemas / 9 modules" survived
three releases).

The check is source-scan based (no import of the CLIs): each script's
``add_parser("...")`` / ``add_argument("--...")`` calls are parsed from its
source, plus the common flags every script gets from ``swarmlib``. Subcommand
scoping is tracked by indentation blocks, so a flag documented for ``enter``
is verified against ``enter``'s own parser, not against the script's union.

Run from the skill root::

    python -m unittest discover -s tests -p "test_docs.py" -v
"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

try:
    import helpers
except ImportError:  # pragma: no cover
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import helpers

SKILL_ROOT = helpers.SKILL_ROOT
SCRIPTS_DIR = SKILL_ROOT / "scripts"

# Documents whose command lines are treated as copy-paste truth. Historical
# incident retrospectives (examples/incident-*.md) quote past runs verbatim
# and are deliberately excluded.
DOC_GLOBS = [
    "SKILL.md",
    "README.md",
    "protocols/*.md",
    "reference/*.md",
    "templates/worker/*.md",
]

COMMON_FLAGS = {
    "--home", "--project", "--agent", "--client", "--session", "--json",
    "--quiet",
}

FLAG_RE = re.compile(r"(?<![\w-])(--[a-z][a-z0-9-]*)")
CMD_RE = re.compile(r"scripts/([a-z_]+\.py)(?:\s+([a-z][a-z-]*))?")
ADD_ARGUMENT_RE = re.compile(r"add_argument\(\s*[\"'](--[a-z0-9-]+)[\"']")
PSEUDO_SUBCOMMANDS = {
    # documented as `score_tasks.py pheromone add/list/prune`: the second
    # token is the real subcommand, so `pheromone` itself must not fail.
    "score_tasks.py": {"pheromone"},
}
# Generic file placeholders inside example commands (``scripts/x.py`` in a
# board note example is a *file*, not a CLI reference).
PLACEHOLDER_SCRIPTS = {"x.py"}
SKIP_FLAG_TOKENS = {"--"}  # option-list terminator, never a real flag


def _flags_of(parser):
    flags = set()
    for action in parser._actions:
        for option in action.option_strings:
            flags.add(option)
    return flags


def _subparsers_of(parser):
    found = []
    for action in parser._actions:
        choices = getattr(action, "choices", None)
        if isinstance(choices, dict) and choices:
            found.append(choices)
    return found


def script_surfaces():
    """``{script: {subcommand_or_None: set(flags)}}`` via real argparse trees.

    Runtime introspection instead of source regexes: every CLI exposes
    ``add_subcommands(subparsers, top)`` (or ``build_parser()`` for the
    monitor), so importing the module and letting argparse build the real
    tree cannot drift from what a terminal actually accepts. Scripts with no
    subcommands and no shared builder fall back to a source scan.
    """
    import argparse
    import importlib

    surfaces = {}
    sys.path.insert(0, str(SCRIPTS_DIR))
    try:
        for path in sorted(SCRIPTS_DIR.glob("*.py")):
            name = path.name
            if name == "swarmlib.py" or name.startswith("__"):
                continue
            try:
                module = importlib.import_module(name[:-3])
            except Exception:
                surfaces[name] = {None: set(ADD_ARGUMENT_RE.findall(
                    path.read_text(encoding="utf-8")))}
                continue
            surface = {}
            if hasattr(module, "add_subcommands"):
                top = argparse.ArgumentParser(prog=name)
                subparsers = top.add_subparsers(dest="cmd")
                module.add_subcommands(subparsers, top)
                parser = top
            elif hasattr(module, "build_parser"):
                parser = module.build_parser()
            else:
                surface[None] = set(ADD_ARGUMENT_RE.findall(
                    path.read_text(encoding="utf-8")))
                surfaces[name] = surface
                continue
            surface[None] = _flags_of(parser)
            stack = [(parser, surface[None])]
            while stack:
                current, inherited = stack.pop()
                for choices in _subparsers_of(current):
                    for sub_name, sub_parser in choices.items():
                        flags = inherited | _flags_of(sub_parser)
                        surface[sub_name] = flags
                        # nested subcommands (``pheromone`` -> ``add``)
                        stack.append((sub_parser, flags))
            surfaces[name] = surface
    finally:
        pass
    return surfaces


def doc_command_sites():
    """Yield ``(doc_path, line_no, script, subcommand, flags)`` triples."""
    for pattern in DOC_GLOBS:
        for doc in sorted(SKILL_ROOT.glob(pattern)):
            text = doc.read_text(encoding="utf-8")
            # join shell continuations so multi-line commands are one logical line
            logical = re.sub(r"\\\s*\n\s*", " ", text)
            for line_no, line in enumerate(logical.splitlines(), start=1):
                for match in CMD_RE.finditer(line):
                    script, sub = match.group(1), match.group(2)
                    if script in PLACEHOLDER_SCRIPTS:
                        continue
                    tail = line[match.end():]
                    # v1.12: `swarm.py election <sub>` has one more real
                    # dispatcher level; docs spell `election platform --file`.
                    if script == "swarm.py" and sub in ("election", "input"):
                        nested = re.match(r"\s+([a-z][a-z0-9-]*)", tail)
                        if nested:
                            sub = nested.group(1)
                    # stop at the next documented command on the same line
                    nxt = CMD_RE.search(tail)
                    if nxt:
                        tail = tail[:nxt.start()]
                    flags = set(FLAG_RE.findall(tail)) - SKIP_FLAG_TOKENS
                    yield doc, line_no, script, sub, flags


class DocCommandSurfaceTests(unittest.TestCase):
    """Every documented script/subcommand/flag exists in argparse."""

    @classmethod
    def setUpClass(cls):
        cls.surfaces = script_surfaces()

    def test_documented_scripts_exist(self):
        missing = set()
        for doc, _line, script, _sub, _flags in doc_command_sites():
            if script not in self.surfaces:
                missing.add("%s: scripts/%s" % (doc.name, script))
        self.assertEqual(missing, set(),
                         msg="documents reference scripts that do not exist")

    def test_documented_subcommands_exist(self):
        problems = []
        for doc, line, script, sub, _flags in doc_command_sites():
            if sub is None:
                continue
            surface = self.surfaces.get(script, {})
            allowed = set(surface) | PSEUDO_SUBCOMMANDS.get(script, set())
            if sub not in allowed:
                problems.append("%s:%d scripts/%s %s" % (doc.name, line, script, sub))
        self.assertEqual(
            problems, [],
            msg="documented subcommands missing from argparse "
                "(first 10: %s)" % problems[:10])

    def test_documented_flags_exist(self):
        problems = []
        for doc, line, script, sub, flags in doc_command_sites():
            surface = self.surfaces.get(script, {})
            if sub in PSEUDO_SUBCOMMANDS.get(script, set()):
                # `pheromone add ...`: the flags belong to the nested real
                # subcommand, so verify against the script's full union
                sub = None
            candidates = set()
            # flags may live on the subcommand parser, the top-level parser
            # (common flags), or — when the sub cannot be resolved — anywhere
            # in the script
            if sub is not None and sub in surface:
                candidates |= surface[sub]
            candidates |= surface.get(None, set())
            candidates |= COMMON_FLAGS
            if sub is None:
                for flag_set in surface.values():
                    candidates |= flag_set
            for flag in flags:
                if flag not in candidates:
                    problems.append("%s:%d scripts/%s%s %s"
                                    % (doc.name, line, script,
                                       (" " + sub) if sub else "", flag))
        self.assertEqual(
            problems, [],
            msg="documented flags missing from argparse "
                "(first 10: %s)" % problems[:10])


class ReadmeNumericClaimTests(unittest.TestCase):
    """README numeric claims match the tree (tests / schemas / modules)."""

    @classmethod
    def setUpClass(cls):
        cls.readme = (SKILL_ROOT / "README.md").read_text(encoding="utf-8")

    def count_tests(self):
        total = 0
        for path in (SKILL_ROOT / "tests").glob("test_*.py"):
            total += len(re.findall(r"^\s+def test_", path.read_text(encoding="utf-8"),
                                    flags=re.MULTILINE))
        return total

    def test_readme_test_count_matches(self):
        claimed = [int(m) for m in re.findall(r"(\d+)\s*(?:个契约测试|个契约测试通过|tests)", self.readme)]
        claimed = [c for c in claimed if c > 10]  # ignore small numbers like "3 个测试文件"
        actual = self.count_tests()
        self.assertTrue(claimed, msg="README no longer states a test count?")
        self.assertIn(actual, claimed,
                      msg="README claims %s tests but the tree defines %d; "
                          "update README (and SKILL.md) counts"
                          % (claimed, actual))

    def test_readme_schema_count_matches(self):
        actual = len(list((SKILL_ROOT / "schemas").glob("*.schema.json")))
        claimed = [int(m) for m in
                   re.findall(r"(\d+)\s*份?(?:\s*strict JSON Schema|schemas)", self.readme)]
        claimed = [c for c in claimed if c > 0]
        if claimed:
            self.assertIn(actual, claimed,
                          msg="README claims %s schemas, tree has %d" % (claimed, actual))

    def test_readme_module_count_matches(self):
        # doctor's "N modules import cleanly" list lives in swarm.py
        src = (SCRIPTS_DIR / "swarm.py").read_text(encoding="utf-8")
        match = re.search(r"SCRIPT_MODULES\s*=\s*\[(.*?)\]", src, flags=re.S)
        self.assertIsNotNone(match, msg="swarm.py SCRIPT_MODULES list not found")
        modules = re.findall(r"[\"']([a-z_]+)[\"']", match.group(1))
        actual = len(modules)
        claimed = [int(m) for m in
                   re.findall(r"(\d+)\s*modules", self.readme)]
        if claimed:
            self.assertIn(actual, claimed,
                          msg="README claims %s modules, doctor imports %d"
                              % (claimed, actual))


class SkillVersionClaimTests(unittest.TestCase):

    def test_version_constant_matches_readme_changelog(self):
        sys.path.insert(0, str(SCRIPTS_DIR))
        try:
            import swarmlib as lib
        finally:
            pass
        version = lib.SKILL_VERSION
        major_minor = ".".join(version.split(".")[:2])
        readme = (SKILL_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("v%s" % major_minor, readme,
                      msg="swarmlib.SKILL_VERSION is %s but README has no "
                          "v%s changelog entry" % (version, major_minor))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
