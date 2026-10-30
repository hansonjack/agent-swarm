"""Library-level unit tests for scripts/swarmlib.py against CONTRACT §6, §8.3, §9.

These tests import swarmlib directly. While the engine is still being written they skip
with an explicit ``blocked: scripts/swarmlib.py missing`` message. Where the contract does
not pin the public function name (decay / scoring / exclusive-create / event-append), the
test probes a list of plausible documented names and skips with the probed list instead of
guessing; the CLI-level equivalents of those behaviours are covered end-to-end in
test_acceptance.py (same contract sections).
"""
from __future__ import annotations

import hashlib
import importlib
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

try:
    import helpers
except ImportError:  # pragma: no cover - direct `python tests/test_unit.py`
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import helpers


# --------------------------------------------------------------------------------------
# probing helpers
# --------------------------------------------------------------------------------------

def find_callable(module, *names):
    for name in names:
        candidate = getattr(module, name, None)
        if callable(candidate):
            return name, candidate
    return None, None


def error_code(exc):
    """Best-effort SwarmError code extraction (CONTRACT §7.1 error.code)."""
    for attr in ("code", "error_code"):
        value = getattr(exc, attr, None)
        if isinstance(value, str) and value:
            return value
    if exc.args and isinstance(exc.args[0], dict):
        value = exc.args[0].get("code")
        if isinstance(value, str):
            return value
    if exc.args and isinstance(exc.args[0], str):
        return exc.args[0]
    return None


def signature_of(fn):
    try:
        return str(inspect.signature(fn))
    except (TypeError, ValueError):  # pragma: no cover - C builtins
        return "<unknown signature>"


def call_variants(fn, variants):
    """Call ``fn`` with the first argument shape that does not raise TypeError.

    Returns (called, result_or_None, last_exception).
    TypeError is treated as a signature mismatch because the contract does not pin the
    signatures of the probed helpers.
    """
    last = None
    for args, kwargs in variants:
        try:
            return True, fn(*args, **kwargs), None
        except TypeError as exc:
            last = exc
    return False, None, last


# --------------------------------------------------------------------------------------
# CONTRACT §9: schema-subset validator
# --------------------------------------------------------------------------------------

class ValidatorSubsetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lib = helpers.require_swarmlib()
        plugin = getattr(cls.lib, "validate_instance", None)
        if not callable(plugin):
            raise unittest.SkipTest("blocked: swarmlib.validate_instance missing (public API, CONTRACT §9)")
        cls.validate = staticmethod(plugin)

    def _validate(self, schema, doc):
        errors = self.validate(schema, doc)
        self.assertIsInstance(errors, list, msg="validate_instance must return a list, got %r" % (errors,))
        for entry in errors:
            self.assertIsInstance(entry, str, msg="validate_doc entries must be strings, got %r" % (entry,))
        return errors

    def assert_validity(self, schema, doc, expected_valid, label):
        errors = self._validate(schema, doc)
        if expected_valid:
            self.assertEqual(errors, [], msg="%s: expected valid, got errors %r\nschema=%r\ndoc=%r"
                                            % (label, errors, schema, doc))
        else:
            self.assertTrue(errors, msg="%s: expected validation errors, got none\nschema=%r\ndoc=%r"
                                        % (label, schema, doc))
            self.assertIn(":", errors[0], msg="%s: errors should be '<json path>: <message>', got %r"
                                              % (label, errors))

    def test_type_and_required(self):
        schema = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]}
        self.assert_validity(schema, {"a": "x"}, True, "required present")
        self.assert_validity(schema, {"a": 1}, False, "type mismatch")
        self.assert_validity(schema, {}, False, "required missing")
        self.assert_validity({"type": "string"}, "text", True, "top-level type")

    def test_additional_properties_false(self):
        schema = {"type": "object", "properties": {"a": {"type": "string"}}, "additionalProperties": False}
        self.assert_validity(schema, {"a": "x"}, True, "declared property")
        self.assert_validity(schema, {"a": "x", "b": 1}, False, "extra top-level property")

    def test_enum_const_pattern(self):
        self.assert_validity({"type": "object", "properties": {"s": {"enum": ["a", "b"]}}},
                             {"s": "a"}, True, "enum member")
        self.assert_validity({"type": "object", "properties": {"s": {"enum": ["a", "b"]}}},
                             {"s": "c"}, False, "enum outsider")
        self.assert_validity({"type": "object", "properties": {"s": {"const": "fixed"}}},
                             {"s": "fixed"}, True, "const match")
        self.assert_validity({"type": "object", "properties": {"s": {"const": "fixed"}}},
                             {"s": "other"}, False, "const mismatch")
        pattern = {"type": "object", "properties": {"task_id": {"type": "string", "pattern": "^T-[0-9]{3,}$"}}}
        self.assert_validity(pattern, {"task_id": "T-001"}, True, "pattern match")
        self.assert_validity(pattern, {"task_id": "T-1"}, False, "pattern mismatch")

    def test_format_datetime(self):
        schema = {"type": "object", "properties": {"ts": {"type": "string", "format": "date-time"}}}
        self.assert_validity(schema, {"ts": "2026-10-30T02:23:49Z"}, True, "RFC3339 seconds UTC")
        self.assert_validity(schema, {"ts": "2026-10-30 02:23:49"}, False, "space separated ts")
        self.assert_validity(schema, {"ts": "2026-10-30T02:23:49.123Z"}, False, "fractional seconds rejected")
        self.assert_validity(schema, {"ts": "2026-10-30T10:23:49+08:00"}, False, "offset ts rejected")

    def test_numeric_bounds(self):
        self.assert_validity({"type": "object", "properties": {"priority": {"type": "integer", "minimum": 0, "maximum": 100}}},
                             {"priority": 0}, True, "minimum boundary")
        self.assert_validity({"type": "object", "properties": {"priority": {"type": "integer", "minimum": 0, "maximum": 100}}},
                             {"priority": 100}, True, "maximum boundary")
        self.assert_validity({"type": "object", "properties": {"priority": {"type": "integer", "minimum": 0, "maximum": 100}}},
                             {"priority": 101}, False, "maximum exceeded")
        exclusive = {"type": "object", "properties": {"p0": {"type": "number", "exclusiveMinimum": 0, "maximum": 1}}}
        self.assert_validity(exclusive, {"p0": 0}, False, "exclusiveMinimum boundary")
        self.assert_validity(exclusive, {"p0": 0.5}, True, "exclusiveMinimum inside")
        self.assert_validity(exclusive, {"p0": 1}, True, "maximum inclusive boundary")
        self.assert_validity({"type": "object", "properties": {"lambda": {"type": "number", "exclusiveMaximum": 1}}},
                             {"lambda": 1}, False, "exclusiveMaximum boundary")

    def test_string_and_array_bounds(self):
        self.assert_validity({"type": "object", "properties": {"s": {"type": "string", "minLength": 1}}},
                             {"s": ""}, False, "minLength")
        self.assert_validity({"type": "object", "properties": {"s": {"type": "string", "maxLength": 3}}},
                             {"s": "abcd"}, False, "maxLength")
        minitems = {"type": "object", "properties": {"items": {"type": "array", "minItems": 1, "items": {"type": "string"}}}}
        self.assert_validity(minitems, {"items": []}, False, "minItems")
        self.assert_validity(minitems, {"items": ["one"]}, True, "minItems satisfied")
        self.assert_validity(minitems, {"items": [1]}, False, "items type")
        unique = {"type": "object", "properties": {"xs": {"type": "array", "uniqueItems": True}}}
        self.assert_validity(unique, {"xs": ["a", "b"]}, True, "unique array")
        self.assert_validity(unique, {"xs": ["a", "a"]}, False, "duplicate array items")
        maxitems = {"type": "object", "properties": {"xs": {"type": "array", "maxItems": 1}}}
        self.assert_validity(maxitems, {"xs": ["a", "b"]}, False, "maxItems")

    def test_allOf_anyOf_oneOf_ref(self):
        all_of = {
            "type": "object",
            "allOf": [
                {"type": "object", "properties": {"a": {"type": "integer"}}, "required": ["a"]},
                {"type": "object", "properties": {"b": {"type": "string"}}, "required": ["b"]},
            ],
        }
        self.assert_validity(all_of, {"a": 1, "b": "x"}, True, "allOf satisfied")
        self.assert_validity(all_of, {"a": 1}, False, "allOf missing branch property")

        any_of = {"type": "object", "properties": {"v": {"anyOf": [{"type": "string"}, {"type": "integer"}]}}}
        self.assert_validity(any_of, {"v": "x"}, True, "anyOf first")
        self.assert_validity(any_of, {"v": 3}, True, "anyOf second")
        self.assert_validity(any_of, {"v": True}, False, "anyOf none")

        one_of = {"type": "object", "properties": {"v": {"oneOf": [{"type": "string"}, {"type": "integer"}]}}}
        self.assert_validity(one_of, {"v": "x"}, True, "oneOf single match")
        self.assert_validity(one_of, {"v": 3}, True, "oneOf single match integer")
        self.assert_validity(one_of, {"v": 3.5}, False, "oneOf no match")
        overlapping = {"type": "object", "properties": {"v": {"oneOf": [{"type": "number"}, {"type": "integer"}]}}}
        self.assert_validity(overlapping, {"v": 3}, False, "oneOf multiple matches must error")

        ref_schema = {
            "type": "object",
            "properties": {"child": {"$ref": "#/definitions/child"}},
            "definitions": {
                "child": {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}
            },
        }
        self.assert_validity(ref_schema, {"child": {"n": 1}}, True, "$ref satisfied")
        self.assert_validity(ref_schema, {"child": {"n": "x"}}, False, "$ref violation")

    def test_unknown_keywords_ignored(self):
        schema = {"type": "object", "x-unknown-keyword": 123, "properties": {"a": {"type": "string"}}}
        self.assert_validity(schema, {"a": "x"}, True, "unknown keyword ignored")


# --------------------------------------------------------------------------------------
# CONTRACT §4 + §9: the shipped schemas accept valid fixtures and reject invalid ones
# --------------------------------------------------------------------------------------

FIXTURE_SCHEMAS = (
    ("project", "project.json"),
    ("task", "task.json"),
    ("claim", "claim.json"),
    ("event", "event.json"),
    ("delivery", "delivery.json"),
    ("agent", "agent.json"),
    ("handoff", "handoff.json"),
    ("decision", "decision.json"),
    ("pheromone", "pheromone.json"),
)


class SchemaFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lib = helpers.require_swarmlib()
        helpers.require_schemas(*[name for name, _ in FIXTURE_SCHEMAS])
        load_schema = getattr(cls.lib, "load_schema", None)
        validate = getattr(cls.lib, "validate_doc", None)
        if not callable(load_schema) or not callable(validate):
            raise unittest.SkipTest("blocked: swarmlib.load_schema / validate_doc missing (CONTRACT §9 names them)")
        cls.load_schema = staticmethod(load_schema)
        cls.validate = staticmethod(validate)
        helpers.require_fixtures(*["valid/" + filename for _, filename in FIXTURE_SCHEMAS])

    def _errors(self, schema_name, doc):
        errors = self.validate(schema_name, doc)
        self.assertIsInstance(errors, list, msg="validate_doc must return a list")
        return errors

    def test_valid_fixtures_accepted(self):
        for schema_name, filename in FIXTURE_SCHEMAS:
            with self.subTest(schema=schema_name, fixture=filename):
                doc = helpers.load_fixture("valid/" + filename)
                errors = self._errors(schema_name, doc)
                self.assertEqual(errors, [], msg="schemas/%s.schema.json rejected valid fixture %s: %r"
                                                 % (schema_name, filename, errors))

    def test_invalid_fixtures_rejected(self):
        for schema_name, _ in FIXTURE_SCHEMAS:
            invalid_dir = helpers.FIXTURES_DIR / "invalid"
            if invalid_dir.is_dir():
                for path in sorted(invalid_dir.glob(schema_name + "_*.json")):
                    with self.subTest(schema=schema_name, fixture=path.name):
                        doc = helpers.read_json_file(path)
                        errors = self._errors(schema_name, doc)
                        self.assertTrue(errors, msg="schemas/%s.schema.json accepted invalid fixture tests/fixtures/invalid/%s"
                                                    % (schema_name, path.name))

    def test_task_schema_rejects_bad_status_and_extra_property(self):
        base = helpers.load_fixture("valid/task.json")
        bad_status = json.loads(json.dumps(base))
        bad_status["status"] = "done"
        self.assertTrue(self._errors("task", bad_status), msg="schema must reject status 'done'")
        extra = json.loads(json.dumps(base))
        extra["surprise"] = True
        self.assertTrue(self._errors("task", extra), msg="schema must reject extra top-level property")

    def test_a15_project_identity_patterns_and_goal_key(self):
        # CONTRACT §13 A15.1: project_id widens to ^P-<slug>-<6..16 hex>$ (deterministic ids
        # are P-goal-<12hex>) and PROJECT.json gains an optional goal_key (^[0-9a-f]{16}$).
        schema_text = json.dumps(self.load_schema("project")).replace(" ", "")
        if "goal_key" not in schema_text or "6,16" not in schema_text:
            raise unittest.SkipTest(
                "blocked: schemas/project.schema.json is not A15-widened yet "
                "(needs optional goal_key and project_id suffix {6,16} hex); repro: cd %s && "
                "python -c \"import json;print(json.load(open('schemas/project.schema.json')))\"" % helpers.SKILL_ROOT)
        helpers.require_fixtures("valid/project.json", "valid/project_goal.json")
        legacy = helpers.load_fixture("valid/project.json")
        goal_doc = helpers.load_fixture("valid/project_goal.json")
        self.assertRegex(goal_doc.get("project_id", ""), helpers.GOAL_PROJECT_ID_RE)
        self.assertRegex(goal_doc.get("goal_key", ""), helpers.GOAL_KEY_RE)

        # legacy P-<slug>-<6hex> and deterministic P-goal-<12hex> + goal_key are both valid
        self.assertEqual(self._errors("project", legacy), [],
                         msg="CONTRACT §13 A15.1: legacy P-<slug>-<6hex> ids must stay valid")
        self.assertEqual(self._errors("project", goal_doc), [],
                         msg="CONTRACT §13 A15.1: P-goal-<12hex> + goal_key must be valid")

        mutable = json.loads(json.dumps(goal_doc))
        for bad_id in ("P-goal-01234", "P-goal-zzzzzzzzzzzz", "P-goal-"):
            with self.subTest(project_id=bad_id):
                doc = json.loads(json.dumps(goal_doc))
                doc["project_id"] = bad_id
                self.assertTrue(self._errors("project", doc),
                                msg="CONTRACT §13 A15.1: invalid project_id %r must be rejected" % bad_id)
        for bad_key in ("0123456789ABCDEF", "0123456789abcde", "", "0" * 17):
            with self.subTest(goal_key=bad_key):
                doc = json.loads(json.dumps(goal_doc))
                doc["goal_key"] = bad_key
                self.assertTrue(self._errors("project", doc),
                                msg="CONTRACT §13 A15.1: invalid goal_key %r must be rejected" % bad_key)

        # goal_key is OPTIONAL: a project without it is still valid
        without_key = json.loads(json.dumps(goal_doc))
        del without_key["goal_key"]
        self.assertEqual(self._errors("project", without_key), [],
                         msg="CONTRACT §13 A15.1: goal_key is optional on PROJECT.json")
        del mutable

    def test_schema_files_are_json_objects_with_additional_properties_false(self):
        for schema_name, _ in FIXTURE_SCHEMAS:
            with self.subTest(schema=schema_name):
                schema = self.load_schema(schema_name)
                self.assertIsInstance(schema, dict)
                if "properties" in schema:
                    self.assertIs(schema.get("additionalProperties"), False,
                                  msg="CONTRACT §4: top-level additionalProperties must be false in %s" % schema_name)


# --------------------------------------------------------------------------------------
# CONTRACT §3: identifier helpers (probed; CLI format assertions live in test_acceptance)
# --------------------------------------------------------------------------------------

class IdHelperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lib = helpers.require_swarmlib()

    def test_slugify(self):
        name, slugify = find_callable(self.lib, "slugify", "slug", "normalize_slug")
        if slugify is None:
            raise unittest.SkipTest("blocked: swarmlib slugify helper not found (CONTRACT §3 documents the transform)")
        self.assertEqual(slugify("My Big Project!!"), "my-big-project")
        self.assertEqual(slugify("  UPPER_case  "), "upper-case")
        self.assertEqual(slugify("!!!"), "project", msg="documented fallback slug is 'project'")
        long_slug = slugify("a" * 80)
        self.assertLessEqual(len(long_slug), 40, msg="slug must be truncated to 40 chars")
        self.assertGreaterEqual(len(long_slug), 2, msg="slug must be 2-40 chars")

    def test_project_id_generator(self):
        name, make_project_id = find_callable(
            self.lib, "new_project_id", "make_project_id", "allocate_project_id", "project_id_for")
        if make_project_id is None:
            raise unittest.SkipTest("blocked: swarmlib project-id helper not found (CONTRACT §3: P-<slug>-<6hex>)")
        project_id = make_project_id("Agent Swarm Protocol")
        self.assertRegex(project_id, helpers.PROJECT_ID_RE)
        self.assertNotEqual(make_project_id("Agent Swarm Protocol"), project_id,
                            msg="project ids must include 6 random hex chars")

    def test_fencing_token_generator(self):
        name, make_token = find_callable(
            self.lib, "new_fencing_token", "make_fencing_token", "fencing_token", "allocate_fencing_token")
        if make_token is None:
            raise unittest.SkipTest("blocked: swarmlib fencing-token helper not found (CONTRACT §3: <seq>-<8hex>)")
        called, token, _ = call_variants(make_token, [((1,), {})])
        if not called:
            raise unittest.SkipTest("blocked: swarmlib.%s signature %s not recognised" % (name, signature_of(make_token)))
        self.assertRegex(token, helpers.FENCING_RE)
        self.assertTrue(token.startswith("1-"), msg="fencing token must embed the claim_seq: %r" % token)


# --------------------------------------------------------------------------------------
# CONTRACT §8.3: decay p0 * exp(-lambda * age_days), clamped [0,1]
# --------------------------------------------------------------------------------------

class DecayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lib = helpers.require_swarmlib()
        cls.fn_name, fn = find_callable(
            cls.lib, "decay_strength", "decayed_strength", "compute_strength", "pheromone_strength")
        if fn is None:
            raise unittest.SkipTest(
                "blocked: swarmlib decay helper not found; probed decay_strength. CONTRACT §8.3 fixes the "
                "math; the CLI-level equivalent is asserted in PheromoneTests.test_decay_math_via_pheromone_list.")
        cls.fn = staticmethod(fn)

    def strength(self, p0, lam, age_days):
        created_at = helpers.ts_days_ago(age_days)
        called, value, mismatch = call_variants(
            self.fn,
            [((p0, lam, created_at), {}),
             ((), {"p0": p0, "lambda": lam, "created_at": created_at})],
        )
        if not called:
            raise unittest.SkipTest("blocked: swarmlib.%s signature %s not recognised (%r)"
                                    % (self.fn_name, signature_of(self.fn), mismatch))
        self.assertIsInstance(value, (int, float), msg="decay helper must return a number, got %r" % (value,))
        return float(value)

    def test_decay_at_ten_days(self):
        expected = 0.8 * 2.718281828459045 ** (-0.01 * 10.0)
        self.assertAlmostEqual(self.strength(0.8, 0.01, 10.0), expected, places=6,
                               msg="CONTRACT §8.3: strength = p0*exp(-lambda*age_days)")

    def test_decay_at_zero_age_is_p0(self):
        self.assertAlmostEqual(self.strength(0.8, 0.01, 0.0), 0.8, places=9)

    def test_zero_lambda_never_decays(self):
        self.assertAlmostEqual(self.strength(0.8, 0.0, 1000.0), 0.8, places=9)

    def test_decay_is_monotonic_and_clamped(self):
        self.assertGreater(self.strength(0.8, 0.01, 1.0), self.strength(0.8, 0.01, 30.0))
        for value in (self.strength(1.0, 0.0, 0.0), self.strength(1.0, 0.5, 100.0)):
            self.assertGreaterEqual(value, 0.0)
            self.assertLessEqual(value, 1.0)


# --------------------------------------------------------------------------------------
# CONTRACT §8.1: score normalization, bounds, component semantics
# --------------------------------------------------------------------------------------

TASK = {
    "task_id": "T-001",
    "project_id": "P-test-abcdef",
    "title": "Score me",
    "type": "research",
    "status": "ready",
    "objective": "score",
    "inputs": [],
    "outputs": ["artifacts/out.md"],
    "dependencies": [],
    "acceptance_criteria": ["done"],
    "required_capabilities": ["research"],
    "estimated_cost": 2,
    "priority": 80,
    "risk_level": "low",
    "deadline": None,
    "benefit": 60,
    "claim": None,
    "result": None,
    "created_by": "A-test-01",
    "created_at": helpers.ts_days_ago(1),
    "updated_at": helpers.ts_days_ago(1),
    "version": 1,
}

AGENT = {
    "agent_id": "A-test-01",
    "client": "other",
    "capabilities": ["research", "documentation"],
    "status": "active",
    "max_concurrency": 2,
    "current_tasks": [],
    "joined_at": helpers.ts_days_ago(2),
    "last_seen": helpers.ts_seconds_ago(5),
    "metadata": {},
    "version": 1,
}

CONFIG = {
    "version": 1,
    "defaults": {
        "score_weights": {
            "capability": 0.30, "priority": 0.20, "urgency": 0.15,
            "benefit": 0.20, "cost": 0.10, "load": 0.05,
        }
    },
}


def _score_value(result):
    if isinstance(result, (int, float)):
        return float(result)
    if isinstance(result, dict):
        for key in ("final", "score", "value"):
            if isinstance(result.get(key), (int, float)):
                return float(result[key])
    return None


PROJECT = {
    "project_id": "P-test-abcdef",
    "name": "Scoring project",
    "status": "active",
    "phase": "implementation",
    "goal": {"statement": "score"},
    "policy": {"lease_seconds": 1800, "require_verification": True},
}


class ScoringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lib = helpers.require_swarmlib()
        cls.fn_name, fn = find_callable(cls.lib, "score_task", "compute_score", "task_score", "score_candidate")
        if fn is None:
            raise unittest.SkipTest(
                "blocked: swarmlib scoring helper not found; probed score_task. CONTRACT §8.1 fixes the "
                "formula; component semantics are asserted end-to-end by 'score_tasks.py explain' "
                "in SelectionTests.")
        cls.fn = staticmethod(fn)

    def score(self, task=None, agent=None, config=None):
        result = self.fn(task if task is not None else TASK,
                         agent if agent is not None else AGENT,
                         PROJECT,
                         config if config is not None else CONFIG)
        self.assertIsInstance(result, dict, msg="score_task must return the explainable score mapping")
        self.assertIn("final", result, msg="score_task result must expose 'final' (CONTRACT §8.1)")
        return float(result["final"])

    def test_score_bounds_and_weight_normalization(self):
        base = self.score()
        self.assertGreaterEqual(base, -1.0, msg="CONTRACT §8.1: score in [-1,1]")
        self.assertLessEqual(base, 1.0, msg="CONTRACT §8.1: score in [-1,1]")
        doubled = json.loads(json.dumps(CONFIG))
        for key in doubled["defaults"]["score_weights"]:
            doubled["defaults"]["score_weights"][key] *= 2.0
        self.assertAlmostEqual(base, self.score(config=doubled), places=9,
                               msg="CONTRACT §8.1: score must be normalized by sum(weights)")

    def test_capability_and_load_affect_score(self):
        no_caps = json.loads(json.dumps(AGENT))
        no_caps["capabilities"] = ["testing"]
        busy = json.loads(json.dumps(AGENT))
        busy["current_tasks"] = ["T-002", "T-003"]
        self.assertLess(self.score(agent=no_caps), self.score(agent=AGENT),
                        msg="CONTRACT §8.1: missing required capabilities lowers the score")
        self.assertLess(self.score(agent=busy), self.score(agent=AGENT),
                        msg="CONTRACT §8.1: higher agent load lowers the score")


# --------------------------------------------------------------------------------------
# CONTRACT §6.1: directory mutex
# --------------------------------------------------------------------------------------

class LockTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lib = helpers.require_swarmlib()
        plugin = getattr(cls.lib, "lock", None)
        if not callable(plugin):
            raise unittest.SkipTest("blocked: swarmlib.lock missing (CONTRACT §6.1 names it)")
        cls.lock = staticmethod(plugin)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agent-swarm-lock-"))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def test_two_threads_serialize(self):
        order = []
        errors = []

        def worker(tag):
            try:
                with self.lock(self.tmp, "guard"):
                    order.append(("enter", tag, time.monotonic()))
                    time.sleep(0.25)
                    order.append(("exit", tag, time.monotonic()))
            except Exception as exc:  # pragma: no cover - assertion message below
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(tag,)) for tag in (1, 2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(15)
        self.assertEqual(errors, [], msg="CONTRACT §6.1: lock acquisition raised %r" % (errors,))
        self.assertEqual(len(order), 4, msg="both critical sections must complete; observed %r" % (order,))
        enters = [entry for entry in order if entry[0] == "enter"]
        exits = [entry for entry in order if entry[0] == "exit"]
        self.assertGreaterEqual(enters[1][2], exits[0][2],
                                msg="CONTRACT §6.1: second acquisition must follow first release; observed %r" % (order,))

    def test_lock_directory_lifecycle(self):
        lock_dir = self.tmp / ".lock" / "guard.lock"
        with self.lock(self.tmp, "guard"):
            self.assertTrue(lock_dir.is_dir(),
                            msg="CONTRACT §6.1: lock lives at <dir>/.lock/<name>.lock (missing %s)" % lock_dir)
        self.assertFalse(lock_dir.exists(), msg="CONTRACT §6.1: release must remove the lock directory")

    def test_lock_timeout_code(self):
        parameters = set(inspect.signature(self.lock).parameters)
        timeout_kw = None
        for candidate in ("timeout", "lock_timeout", "wait", "acquire_timeout", "timeout_seconds"):
            if candidate in parameters:
                timeout_kw = candidate
                break
        if timeout_kw is None:
            self.skipTest("blocked: swarmlib.lock has no timeout parameter (signature %s); LOCK_TIMEOUT is "
                          "covered by the concurrent-claim acceptance test" % signature_of(self.lock))
        captured = {}

        def contender():
            try:
                with self.lock(self.tmp, "guard", **{timeout_kw: 0.2}):
                    captured["acquired"] = True
            except Exception as exc:
                captured["exc"] = exc

        with self.lock(self.tmp, "guard"):
            thread = threading.Thread(target=contender)
            thread.start()
            thread.join(15)
        self.assertNotIn("acquired", captured,
                         msg="CONTRACT §6.1: contender must not enter while the lock is held")
        exc = captured.get("exc")
        self.assertIsNotNone(exc, msg="CONTRACT §6.1: contender must fail with LOCK_TIMEOUT")
        self.assertEqual(error_code(exc), "LOCK_TIMEOUT",
                         msg="CONTRACT §6.1: timeout error code must be LOCK_TIMEOUT (got %r from %r)"
                             % (error_code(exc), exc))

    def test_stale_lock_is_recovered(self):
        lock_dir = self.tmp / ".lock" / "stale.lock"
        lock_dir.mkdir(parents=True)
        helpers.write_json_file(lock_dir / "owner.json",
                                {"pid": 999999, "host": "gone", "agent_id": "A-test-01",
                                 "acquired_at": helpers.ts_seconds_ago(900)})
        ancient = time.time() - 900
        os.utime(lock_dir, (ancient, ancient))
        try:
            with self.lock(self.tmp, "stale"):
                pass
        except TypeError:
            self.skipTest("blocked: swarmlib.lock signature %s does not support stale recovery arguments"
                          % signature_of(self.lock))
        except Exception as exc:
            self.fail("CONTRACT §6.1: stale lock (mtime 900s old, default stale_lock_seconds=120) must be "
                      "renamed/removed and re-acquired; got %r (code %r)" % (exc, error_code(exc)))


# --------------------------------------------------------------------------------------
# CONTRACT §6.2: CAS versioned writes
# --------------------------------------------------------------------------------------

class CasTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lib = helpers.require_swarmlib()
        plugin = getattr(cls.lib, "write_json_versioned", None)
        if not callable(plugin):
            raise unittest.SkipTest("blocked: swarmlib.write_json_versioned missing (CONTRACT §6.2 names it)")
        cls.write_versioned = staticmethod(plugin)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agent-swarm-cas-"))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.path = self.tmp / "PROJECT.json"
        helpers.write_json_file(self.path, {"version": 1, "value": "seed",
                                            "updated_at": helpers.ts_seconds_ago(60)})

    def _write(self, doc, expected_version):
        try:
            return self.write_versioned(self.path, doc, expected_version)
        except TypeError:
            self.skipTest("blocked: swarmlib.write_json_versioned signature %s not recognised "
                          "(CONTRACT §6.2: (path, doc, expected_version))" % signature_of(self.write_versioned))

    def test_success_bumps_version_and_updated_at(self):
        before = helpers.read_json_file(self.path)
        self._write({"version": 1, "value": "next", "updated_at": before["updated_at"]}, 1)
        doc = helpers.read_json_file(self.path)
        self.assertEqual(doc.get("version"), 2, msg="CONTRACT §6.2: version = expected + 1")
        self.assertEqual(doc.get("value"), "next")
        self.assertRegex(str(doc.get("updated_at")), helpers.TS_RE,
                         msg="CONTRACT §6.2: updated_at must be set to now (UTC RFC3339 seconds)")
        leftovers = [part.name for part in self.tmp.iterdir() if ".tmp" in part.name]
        self.assertEqual(leftovers, [], msg="CONTRACT §6.2: no temp files may survive os.replace")

    def test_stale_expected_version_conflicts(self):
        try:
            self._write({"version": 2, "value": "stale",
                         "updated_at": helpers.ts_seconds_ago(60)}, 2)
        except Exception as exc:
            self.assertEqual(error_code(exc), "VERSION_CONFLICT",
                             msg="CONTRACT §6.2: stale expected version must raise VERSION_CONFLICT "
                                 "(got %r from %r)" % (error_code(exc), exc))
        else:
            self.fail("CONTRACT §6.2: write_json_versioned(..., expected_version=2) on a v1 file must fail "
                      "with VERSION_CONFLICT; it returned without error")
        doc = helpers.read_json_file(self.path)
        self.assertEqual(doc.get("version"), 1, msg="conflicting write must not mutate the file")
        self.assertEqual(doc.get("value"), "seed")


# --------------------------------------------------------------------------------------
# CONTRACT §6.3: O_EXCL atomic create
# --------------------------------------------------------------------------------------

class ExclusiveCreateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lib = helpers.require_swarmlib()
        cls.fn_name, fn = find_callable(
            cls.lib, "create_json_exclusive", "write_json_exclusive", "create_exclusive", "write_exclusive")
        if fn is None:
            raise unittest.SkipTest(
                "blocked: O_EXCL create helper not exposed; probed create_json_exclusive. CONTRACT §6.3 "
                "behaviour is asserted end-to-end by the concurrent-claim acceptance test.")
        cls.fn = staticmethod(fn)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agent-swarm-excl-"))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.path = self.tmp / "claim.json"

    def _create(self, payload):
        called, result, mismatch = call_variants(
            self.fn, [((self.path, payload), {}), ((self.path, payload, 1), {})])
        if not called:
            self.skipTest("blocked: swarmlib.%s signature %s not recognised (%r)"
                          % (self.fn_name, signature_of(self.fn), mismatch))
        return result

    def test_second_create_cannot_clobber(self):
        first = {"claim_seq": 1, "fencing_token": "1-aaaaaaaa"}
        self._create(first)
        original = self.path.read_bytes()
        second = {"claim_seq": 2, "fencing_token": "2-bbbbbbbb"}
        try:
            result = self._create(second)
        except Exception as exc:
            self.assertTrue(isinstance(exc, (FileExistsError, OSError)) or error_code(exc) is not None,
                            msg="CONTRACT §6.3: second exclusive create must raise a conflict error, got %r"
                                % (exc,))
        else:
            self.assertIn(result, (False, None),
                          msg="CONTRACT §6.3: second exclusive create must fail, returned %r" % (result,))
        self.assertEqual(self.path.read_bytes(), original,
                         msg="CONTRACT §6.3: O_EXCL create must never overwrite an existing claim file")


# --------------------------------------------------------------------------------------
# CONTRACT §6.4: append-only event log
# --------------------------------------------------------------------------------------

class EventAppendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lib = helpers.require_swarmlib()
        cls.fn_name, fn = find_callable(cls.lib, "append_event", "append_event_line", "append_jsonl")
        if fn is None:
            raise unittest.SkipTest(
                "blocked: event-append helper not exposed; probed append_event. CONTRACT §6.4 append-only "
                "behaviour is asserted end-to-end in InvariantsTests.test_event_log_append_only.")
        cls.fn = staticmethod(fn)
        helpers.require_fixtures("valid/event.json")

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agent-swarm-events-"))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.pdir = self.tmp / "projects" / "P-test-abcdef"
        self.pdir.mkdir(parents=True)
        (self.pdir / "board" / "events").mkdir(parents=True)
        self.path = self.pdir / "board" / "events" / "2026-10-30.jsonl"

    def _append(self, event):
        called, result, mismatch = call_variants(
            self.fn, [((self.pdir, event), {}), ((self.pdir, event, None), {})])
        if not called:
            self.skipTest("blocked: swarmlib.%s signature %s not recognised (%r)"
                          % (self.fn_name, signature_of(self.fn), mismatch))
        return result

    def test_append_only_and_utf8(self):
        first = helpers.load_fixture("valid/event.json")
        first = json.loads(json.dumps(first))
        first["event_id"] = "E-20261030T023000Z-aaaa"
        first["summary"] = "first"
        second = json.loads(json.dumps(first))
        second["event_id"] = "E-20261030T023001Z-bbbb"
        second["summary"] = "第二个事件"

        self._append(first)
        after_first = self.path.read_text(encoding="utf-8")
        self._append(second)
        after_second = self.path.read_text(encoding="utf-8")

        self.assertTrue(after_second.startswith(after_first),
                        msg="CONTRACT §2.2: event logs are append-only; the existing bytes changed")
        lines = [line for line in after_second.splitlines() if line.strip()]
        self.assertEqual(len(lines), 2, msg="CONTRACT §6.4: one compact JSON line per event")
        decoded = [json.loads(line) for line in lines]
        self.assertEqual(decoded[0]["summary"], "first")
        self.assertEqual(decoded[1]["summary"], "第二个事件", msg="CONTRACT §0.3: UTF-8 round trip")
        self.assertTrue(after_second.endswith("\n"), msg="CONTRACT §6.4: each line is newline terminated")


class A16PathTests(unittest.TestCase):
    """CONTRACT §13 A16.1 — UNC/mounted-share path handling and path-free project ids."""

    @classmethod
    def setUpClass(cls):
        cls.lib = helpers.require_swarmlib()

    def test_unc_and_forward_slash_home_paths_normalize(self):
        normalize = getattr(self.lib, "normalize_home_path", None)
        if not callable(normalize):
            raise unittest.SkipTest(
                "blocked: swarmlib.normalize_home_path missing (CONTRACT §13 A16.1); repro: cd %s && "
                "python -c \"import sys;sys.path.insert(0,'scripts');import swarmlib;"
                "print(swarmlib.normalize_home_path)\"" % helpers.SKILL_ROOT)
        backslash = normalize(r"\\server\share\dir")
        forward = normalize("//server/share/dir")
        self.assertIsInstance(backslash, Path)
        self.assertIsInstance(forward, Path)
        self.assertEqual(os.path.normcase(str(backslash)), os.path.normcase(str(forward)),
                         msg="CONTRACT §13 A16.1: //server/share/dir and \\\\server\\share\\dir "
                             "must normalize to the same path")
        self.assertIn("server", str(backslash).lower())
        self.assertIn("share", str(backslash).lower())
        resolved = self.lib.resolve_home(r"\\server\share\dir")
        self.assertIsInstance(resolved, Path)
        self.assertEqual(os.path.normcase(str(resolved)), os.path.normcase(str(backslash)),
                         msg="CONTRACT §13 A16.1: resolve_home accepts a UNC path without a real share")

    def test_project_ids_never_embed_absolute_paths(self):
        tmp = Path(tempfile.mkdtemp(prefix="agent-swarm-a16-path-"))
        self.addCleanup(shutil.rmtree, str(tmp), True)
        home = tmp / "shared-home"
        init = helpers.invoke("init_swarm.py", ["init"],
                              ["--home", str(home), "--agent", "A-test-01", "--json"])
        self.assertEqual(init.returncode, 0, msg=init.describe("init_swarm.init must succeed"))
        create = helpers.invoke(
            "discover_project.py",
            ["create", "--name", "A16 shared project",
             "--goal-statement", "Verify shared-drive path semantics."],
            ["--home", str(home), "--agent", "A-test-01", "--json"])
        self.assertEqual(create.returncode, 0, msg=create.describe("discover_project.create must succeed"))
        body = create.parse()
        project_id = helpers.find_first_key(body, "project_id")
        self.assertIsNotNone(project_id)
        self.assertRegex(project_id, helpers.PROJECT_ID_RE)
        for forbidden in ("/", "\\", ":", ".."):
            self.assertNotIn(forbidden, project_id,
                             msg="CONTRACT §13 A16.1: project_id must not embed paths: %r" % (project_id,))
        self.assertNotRegex(project_id, r"[A-Za-z]:")
        project = helpers.read_project(home, project_id)
        dumped = json.dumps(project, ensure_ascii=False)
        self.assertNotIn(str(home), dumped,
                         msg="CONTRACT §13 A16.1: PROJECT.json stores ids, not absolute home paths")
        self.assertNotIn(str(helpers.SKILL_ROOT), dumped)


class A17GoalIdentityTests(unittest.TestCase):
    """CONTRACT §13 A17.1 — goal identity unification (path separators + invocation prefix)."""

    @classmethod
    def setUpClass(cls):
        cls.lib = helpers.require_swarmlib()
        if not helpers.a17_available():
            raise unittest.SkipTest(
                "blocked: A17.1 goal normalization not implemented yet (CONTRACT §13 A17); repro: "
                "cd %s && python scripts/swarm.py duplicates --help" % helpers.SKILL_ROOT)

    def test_backslash_and_prefix_variants_share_identity(self):
        normalize = getattr(self.lib, "normalize_goal", None)
        deterministic = getattr(self.lib, "deterministic_project_id", None)
        goal_key = getattr(self.lib, "goal_key", None)
        if not callable(normalize) or not callable(deterministic) or not callable(goal_key):
            raise unittest.SkipTest(
                "blocked: swarmlib.normalize_goal/deterministic_project_id/goal_key missing "
                "(CONTRACT §13 A17.1)")
        incident_backslash = "把D:" + chr(92) + "edrop 下的产品都各自做一个对应的视频"
        incident_forward = "把D:/edrop 下的产品都各自做一个对应的视频"
        variants = [
            incident_backslash,
            incident_forward,
            "/agent-swarm " + incident_forward,
            "用 agent-swarm 执行：" + incident_forward,
            "/agent-swarm: " + incident_backslash,
            "用 agent-swarm 执行: " + incident_backslash,
        ]
        normalized = {normalize(text) for text in variants}
        self.assertEqual(len(normalized), 1,
                         msg="CONTRACT §13 A17.1: path separators and invocation prefixes must "
                             "normalize to one goal identity, got %r" % (normalized,))
        self.assertNotIn(chr(92), next(iter(normalized)),
                         msg="CONTRACT §13 A17.1: backslashes are unified to '/'")
        project_ids = {deterministic(text) for text in variants}
        self.assertEqual(len(project_ids), 1,
                         msg="CONTRACT §13 A17.1: all incident variants must map to one project_id, "
                             "got %r" % (project_ids,))
        project_id = next(iter(project_ids))
        self.assertRegex(project_id, helpers.GOAL_PROJECT_ID_RE)
        self.assertRegex(goal_key(incident_backslash), helpers.GOAL_KEY_RE)
        different = "把数据库迁移到新的服务器并验证备份恢复"
        self.assertNotEqual(deterministic(different), project_id,
                            msg="CONTRACT §13 A17.1: a different goal is a different project")


class ImportSafetyTests(unittest.TestCase):
    """CONTRACT §13 clarification: scripts/swarmlib.py must be importable with no side effects."""

    def test_swarmlib_import_has_no_side_effects(self):
        helpers.require_scripts("swarmlib.py")
        tmp = Path(tempfile.mkdtemp(prefix="agent-swarm-import-"))
        self.addCleanup(shutil.rmtree, str(tmp), True)
        code = "import sys; sys.path.insert(0, %r); import swarmlib; print('IMPORTED')" % str(helpers.SCRIPTS_DIR)
        env = helpers.subprocess_env({"HOME": str(tmp), "USERPROFILE": str(tmp)})
        proc = subprocess.run([sys.executable, "-c", code], cwd=str(tmp), env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        stdout = proc.stdout.decode("utf-8", "replace")
        stderr = proc.stderr.decode("utf-8", "replace")
        self.assertEqual(proc.returncode, 0,
                         msg="importing scripts/swarmlib.py failed:\nstdout:\n%s\nstderr:\n%s" % (stdout, stderr))
        self.assertIn("IMPORTED", stdout)
        leftovers = sorted(path.name for path in tmp.iterdir())
        self.assertEqual(leftovers, [],
                         msg="importing swarmlib must not create files or dirs; found %r" % (leftovers,))


if __name__ == "__main__":
    unittest.main(verbosity=2)
