#!/usr/bin/env python3
"""Console config v4 checks for the input automation smoke (stdlib only).

Verifies three things without touching a real desktop client:
  * the persisted-config normalizer stamps CONFIG_VERSION 4;
  * prepare steps always come from code defaults, not clients.json;
  * retry_attempts defaults follow the client method (cdp=2, dsh-native=1, cli=0)
    and explicit values are honored and clamped to 4.

It also runs the console-plugin node unit tests when a node executable exists.
A missing node is reported as SKIP, never as PASS.
"""
from __future__ import annotations

import json
import pathlib
import shutil
import subprocess

CONFIG_REL = pathlib.Path("console-plugin") / "host" / "config.js"
TEST_DIR_REL = pathlib.Path("console-plugin") / "test"
HARNESS_NAME = "config-harness.mjs"

HARNESS = r"""
import { pathToFileURL } from 'node:url'

const configPath = process.argv[2]
const mod = await import(pathToFileURL(configPath).href)
const defaults = mod.defaultClients()
const stale = mod.normalizeConfig(__LB__
  version: 1,
  clients: __LB__
    zcode: __LB__ prepare: [__LB__ action: 'stale-step' __RB__] __RB__,
    dsh: __LB__ prepare: [__LB__ action: 'stale-step' __RB__] __RB__,
    claude_code: __LB__ prepare: [__LB__ action: 'stale-step' __RB__] __RB__,
  __RB__,
__RB__)
const override = mod.normalizeConfig(__LB__
  clients: __LB__
    zcode: __LB__ retry_attempts: 3 __RB__,
    dsh: __LB__ retry_attempts: 9 __RB__,
    claude_code: __LB__ retry_attempts: 3 __RB__,
  __RB__,
__RB__)
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b)
const checks = __LB__
  version: mod.CONFIG_VERSION === 4 && stale.version === 4,
  prepare_code_owned: same(stale.clients.zcode.prepare, defaults.zcode.prepare || [])
    && same(stale.clients.dsh.prepare, defaults.dsh.prepare || [])
    && same(stale.clients.claude_code.prepare, defaults.claude_code.prepare || []),
  retry_cdp_default: stale.clients.zcode.retry_attempts === 2,
  retry_dsh_default: stale.clients.dsh.retry_attempts === 1,
  retry_cli_default: stale.clients.claude_code.retry_attempts === 0,
  retry_persisted_honored: override.clients.zcode.retry_attempts === 3
    && override.clients.claude_code.retry_attempts === 3,
  retry_clamped: override.clients.dsh.retry_attempts === 4,
  backoff_default: stale.clients.zcode.retry_backoff_ms === 3000,
__RB__
console.log(JSON.stringify(checks))
"""


def _row(name, status, detail, evidence=""):
    return dict(name=name, status=status, detail=detail, evidence=evidence)


def _js_harness():
    return HARNESS.replace("__LB__", chr(123)).replace("__RB__", chr(125))


def _run(argv, cwd, timeout):
    return subprocess.run(argv, cwd=str(cwd), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)


def _evidence(ctx, name, text):
    path = pathlib.Path(ctx["home"]) / "evidence" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return str(path)


def _log_text(argv, run):
    lines = ["command: " + " ".join(argv),
             "exit: " + str(run.returncode),
             "stdout:", run.stdout, "stderr:", run.stderr]
    return chr(10).join(lines) + chr(10)


def check_static(ctx, rows):
    path = pathlib.Path(ctx["repo"]) / CONFIG_REL
    if not path.is_file():
        rows.append(_row("console.config_static", "FAIL", "missing %s" % CONFIG_REL))
        return
    text = path.read_text(encoding="utf-8")
    version_ok = "export const CONFIG_VERSION = 4" in text
    prepare_ok = "merged.prepare = JSON.parse(JSON.stringify(base.prepare || []))" in text
    retry_ok = ("base.method === 'cdp' ? 2" in text
                and "base.method === 'dsh-native' ? 1 : 0" in text)
    ok = version_ok and prepare_ok and retry_ok
    detail = "version=%s prepare_code_owned=%s retry_method_defaults=%s" % (
        version_ok, prepare_ok, retry_ok)
    rows.append(_row("console.config_static", "PASS" if ok else "FAIL", detail, str(path)))


def check_node_tests(ctx, rows, node):
    test_dir = pathlib.Path(ctx["repo"]) / TEST_DIR_REL
    files = sorted(test_dir.glob("*.test.mjs")) if test_dir.is_dir() else []
    if not files:
        rows.append(_row("console.node_tests", "SKIP",
                         "no *.test.mjs under %s" % TEST_DIR_REL))
        return
    argv = [node, "--test"] + [str(item) for item in files]
    try:
        run = _run(argv, ctx["repo"], 180)
    except Exception as exc:
        rows.append(_row("console.node_tests", "FAIL",
                         "node --test crashed: %s: %s" % (type(exc).__name__, exc)))
        return
    evidence = _evidence(ctx, "console-node-tests.log", _log_text(argv, run))
    ok = run.returncode == 0
    tail = (run.stderr or run.stdout or "")[-400:]
    detail = ("node --test passed %d file(s)" % len(files) if ok else
              "node --test failed (exit %s): %s" % (run.returncode, tail))
    rows.append(_row("console.node_tests", "PASS" if ok else "FAIL", detail, evidence))


def check_harness(ctx, rows, node):
    repo = pathlib.Path(ctx["repo"])
    config_path = repo / CONFIG_REL
    if not config_path.is_file():
        rows.append(_row("console.normalize_harness", "FAIL",
                         "missing %s" % CONFIG_REL))
        return
    harness = pathlib.Path(ctx["home"]) / "evidence" / HARNESS_NAME
    harness.parent.mkdir(parents=True, exist_ok=True)
    harness.write_text(_js_harness(), encoding="utf-8")
    argv = [node, str(harness), str(config_path)]
    try:
        run = _run(argv, repo, 60)
        body = json.loads(run.stdout) if run.stdout.strip() else None
    except Exception as exc:
        rows.append(_row("console.normalize_harness", "FAIL",
                         "harness crashed: %s: %s" % (type(exc).__name__, exc)))
        return
    evidence = _evidence(ctx, "console-normalize.log", _log_text(argv, run))
    if run.returncode != 0 or not isinstance(body, dict):
        rows.append(_row("console.normalize_harness", "FAIL",
                         "harness exit %s without JSON: %s" % (
                             run.returncode, (run.stderr or "")[-300:]), evidence))
        return
    groups = [
        ("console.version", ["version"]),
        ("console.prepare_code_owned", ["prepare_code_owned"]),
        ("console.retry_defaults", ["retry_cdp_default", "retry_dsh_default",
                                    "retry_cli_default", "backoff_default"]),
        ("console.retry_override", ["retry_persisted_honored", "retry_clamped"]),
    ]
    for name, keys in groups:
        bad = [key for key in keys if body.get(key) is not True]
        rows.append(_row(name, "PASS" if not bad else "FAIL",
                         "all assertions passed" if not bad else
                         "failed: %s" % ", ".join(bad), evidence))


def run(ctx):
    rows = []
    check_static(ctx, rows)
    node = shutil.which("node")
    if not node:
        rows.append(_row("console.node", "SKIP",
                         "node executable not found on PATH; install Node or skip this layer"))
        return rows
    check_node_tests(ctx, rows, node)
    check_harness(ctx, rows, node)
    return rows
