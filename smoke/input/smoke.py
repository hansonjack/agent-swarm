#!/usr/bin/env python3
"""Input automation smoke runner (Python standard library only).

Runs layered checks against an isolated temporary swarm home:
  core     setup / launch / join / dispatch plumbing
  console  console config v4 normalization and node unit tests
  live     read-only probe of a running DSH console host API (--live)

Usage:
  python smoke/input/smoke.py
  python smoke/input/smoke.py --json
  python smoke/input/smoke.py --live --json

Exit code is 0 only when no check reports FAIL. SKIP and STALE are
reported explicitly and never silently counted as success.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import pathlib
import shutil
import sys
import tempfile
import time


def utc_now():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError('cannot load check module: %s' % path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def collect(module_name, module, ctx):
    if module is None:
        return [dict(name=module_name + '.missing', status='SKIP',
                     detail='check module not found', evidence='')]
    try:
        rows = module.run(ctx)
    except Exception as exc:
        return [dict(name=module_name + '.crash', status='FAIL',
                     detail='%s: %s' % (type(exc).__name__, exc), evidence='')]
    out = []
    for row in rows or []:
        item = dict(row)
        item.setdefault('name', module_name)
        item.setdefault('status', 'FAIL')
        item.setdefault('detail', '')
        item.setdefault('evidence', '')
        out.append(item)
    if not out:
        return [dict(name=module_name + '.empty', status='SKIP',
                     detail='module returned no checks', evidence='')]
    return out


def summarize(rows):
    counts = dict(total=len(rows), passed=0, failed=0, skipped=0, stale=0)
    for row in rows:
        status = row.get('status')
        if status == 'PASS':
            counts['passed'] += 1
        elif status == 'FAIL':
            counts['failed'] += 1
        elif status == 'STALE':
            counts['stale'] += 1
        else:
            counts['skipped'] += 1
    return counts


def print_human(report):
    for row in report.get('checks') or []:
        print('[%s] %s - %s' % (row.get('status'), row.get('name'), row.get('detail')))
        if row.get('evidence'):
            print('    evidence: %s' % row.get('evidence'))
    summary = report.get('summary') or dict()
    print('')
    print('input smoke: %s (pass=%s fail=%s skip=%s stale=%s)' % (
        'OK' if report.get('ok') else 'FAILED',
        summary.get('passed', 0), summary.get('failed', 0),
        summary.get('skipped', 0), summary.get('stale', 0)))
    print('temp home: %s' % report.get('home'))
    for note in report.get('notes') or []:
        print('note: %s' % note)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Input automation smoke project')
    parser.add_argument('--json', action='store_true',
                        help='print one JSON report instead of text')
    parser.add_argument('--live', action='store_true',
                        help='also probe a running DSH console host (read-only)')
    parser.add_argument('--base', default='',
                        help='live host base URL (default: DSH_WEB_URL or http://127.0.0.1:61678)')
    parser.add_argument('--keep', action='store_true',
                        help='keep the temporary swarm home for inspection')
    parser.add_argument('--report', default='',
                        help='write the JSON report to this path (implies --keep)')
    args = parser.parse_args(argv)

    repo = pathlib.Path(__file__).resolve().parents[2]
    home = tempfile.mkdtemp(prefix='agent-swarm-input-smoke-')
    keep = bool(args.keep or args.report)
    ctx = dict(repo=str(repo), home=home, goal='build an input automation smoke project',
               keep=keep, live=bool(args.live), base=args.base)

    modules = [('core', repo / 'smoke' / 'input' / 'checks_core.py'),
               ('console', repo / 'smoke' / 'input' / 'checks_console.py')]
    if args.live:
        modules.append(('live', repo / 'smoke' / 'input' / 'checks_live.py'))

    rows = []
    for name, path in modules:
        module = load_module('smoke_checks_' + name, path) if path.is_file() else None
        rows.extend(collect(name, module, ctx))

    summary = summarize(rows)
    notes = []
    if not args.live:
        notes.append('live layer not requested; pass --live to probe a running host (read-only)')
    if keep:
        notes.append('temp home kept for evidence: %s' % home)
    report = dict(ok=summary['failed'] == 0, generated_at=utc_now(), repo=str(repo),
                  home=home, goal=ctx['goal'], checks=rows, summary=summary, notes=notes)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print_human(report)
    if args.report:
        target = pathlib.Path(args.report)
        if target.parent and not target.parent.is_dir():
            target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(report, ensure_ascii=False, indent=2),
                          encoding='utf-8')
    if not keep:
        shutil.rmtree(home, ignore_errors=True)
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
