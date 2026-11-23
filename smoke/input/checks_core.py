"""Core input automation smoke checks (standard library only).

The first check runs the repository's canonical deterministic harness
(``scripts/input/smoke.py``).  The remaining checks cover the regression
that harness does not name explicitly: the broker must treat a client that
joins as ``claude-code`` as the configured ``claude_code`` target, because
cores normalize both spellings to ``claude-code`` in events.

No real client is launched: dispatch goes through ``broker.dispatch_launch``
with a fake adapter injected through its documented test seam.
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import time

SCRUB = ('AGENT_SWARM_HOME', 'AGENT_SWARM_AGENT', 'AGENT_SWARM_CLIENT',
         'AGENT_SWARM_SESSION', 'AGENT_SWARM_ELECTION', 'AGENT_SWARM_PROJECT',
         'AGENT_SWARM_LAUNCH_ID', 'AGENT_SWARM_GOAL_FILE',
         'AGENT_SWARM_ENTRY_PROMPT', 'AGENT_SWARM_WORKDIR',
         'AGENT_SWARM_TRACE_ID')


def _env(ctx):
    env = dict((key, value) for key, value in os.environ.items() if key not in SCRUB)
    env['AGENT_SWARM_HOME'] = str(ctx['home'])
    env['AGENT_SWARM_ELECTION'] = 'off'
    env['AGENT_SWARM_NO_INPUT_SETUP'] = '1'
    env['PYTHONIOENCODING'] = 'utf-8'
    env['PYTHONUTF8'] = '1'
    return env


def _cli(ctx, script, args, timeout=90):
    argv = ([sys.executable, str(pathlib.Path(ctx['repo']) / 'scripts' / script)]
            + [str(item) for item in args] + ['--json'])
    try:
        proc = subprocess.run(argv, cwd=str(ctx['repo']), env=_env(ctx),
                              capture_output=True, text=True, encoding='utf-8',
                              timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, None, argv, 'TIMEOUT after %ss' % timeout
    except OSError as exc:
        return None, None, argv, '%s: %s' % (type(exc).__name__, exc)
    body = None
    if proc.stdout.strip():
        try:
            body = json.loads(proc.stdout)
        except ValueError:
            body = None
    return proc, body, argv, ''


def _row(name, status, detail, evidence=''):
    return dict(name=name, status=status, detail=detail, evidence=evidence)


def _log(ctx, name, argv, proc, note=''):
    path = pathlib.Path(ctx['home']) / 'evidence' / (name + '.log')
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ['$ ' + subprocess.list2cmdline([str(item) for item in argv])]
    if proc is None:
        lines.append('process: not started')
    else:
        lines.append('exit: %s' % proc.returncode)
        lines.append('stdout:')
        lines.append(proc.stdout.rstrip())
        lines.append('stderr:')
        lines.append(proc.stderr.rstrip())
    if note:
        lines.append('note: ' + note)
    text = chr(10).join(lines) + chr(10)
    path.write_text(text, encoding='utf-8')
    return str(path)


def _error_code(body):
    if not isinstance(body, dict):
        return ''
    error = body.get('error')
    return str((error or {}).get('code') or '') if isinstance(error, dict) else ''


def check_upstream(ctx, rows):
    script = pathlib.Path(ctx['repo']) / 'scripts' / 'input' / 'smoke.py'
    if not script.is_file():
        rows.append(_row('core.upstream_smoke', 'SKIP', 'scripts/input/smoke.py not found'))
        return
    argv = [sys.executable, str(script), '--json']
    try:
        proc = subprocess.run(argv, cwd=str(ctx['repo']), env=_env(ctx),
                              capture_output=True, text=True, encoding='utf-8',
                              timeout=120)
    except Exception as exc:
        rows.append(_row('core.upstream_smoke', 'FAIL',
                         'canonical harness crashed: %s' % exc))
        return
    log = _log(ctx, 'upstream-smoke', argv, proc)
    body = None
    if proc.stdout.strip():
        try:
            body = json.loads(proc.stdout)
        except ValueError:
            body = None
    stages = (body or dict()).get('stages') or []
    failed = [str(stage.get('name')) for stage in stages if not stage.get('ok')]
    ok = proc.returncode == 0 and isinstance(body, dict) and body.get('ok') is True
    detail = ('canonical harness green (%d stages)' % len(stages)) if ok else (
        'canonical harness failed: %s' % (', '.join(failed) or 'exit %s' % proc.returncode))
    rows.append(_row('core.upstream_smoke', 'PASS' if ok else 'FAIL', detail, log))


def check_setup(ctx, rows):
    home = pathlib.Path(ctx['home'])
    proc, body, argv, err = _cli(ctx, 'init_swarm.py', ['init', '--no-input-setup'])
    log = _log(ctx, 'setup-init', argv, proc, err)
    if not (proc and proc.returncode == 0 and body and body.get('ok')):
        rows.append(_row('core.setup', 'FAIL', 'init_swarm failed', log))
        return False
    proc, body, argv, err = _cli(ctx, 'swarm.py',
                                 ['input', 'setup', '--yes',
                                  '--enable', 'dsh,claude_code,zcode'])
    log = _log(ctx, 'setup-config', argv, proc, err)
    cfg_path = home / 'input' / 'clients.json'
    ok = bool(proc and proc.returncode == 0 and body and body.get('ok')
              and cfg_path.is_file())
    detail = 'input setup failed'
    if ok:
        cfg = json.loads(cfg_path.read_text(encoding='utf-8'))
        clients = cfg.get('clients') or dict()
        enabled = sorted(cid for cid, value in clients.items()
                         if isinstance(value, dict) and value.get('enabled'))
        ok = len(clients) == 10 and enabled == ['claude_code', 'dsh', 'zcode']
        detail = 'clients=%d enabled=%s' % (len(clients), ','.join(enabled))
        input_cfg = cfg.get('input')
        if not isinstance(input_cfg, dict):
            input_cfg = dict()
            cfg['input'] = input_cfg
        input_cfg['auto_dispatch'] = False
        cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + chr(10),
                            encoding='utf-8')
    rows.append(_row('core.setup', 'PASS' if ok else 'FAIL', detail, log))
    return ok


def check_launch(ctx, rows):
    home = pathlib.Path(ctx['home'])
    goal = home / 'goal.txt'
    goal.write_text(str(ctx['goal']).strip() + chr(10), encoding='utf-8')
    proc, body, argv, err = _cli(
        ctx, 'swarm.py',
        ['launch', '--client', 'dsh', '--agent', 'A-dsh-host',
         '--goal-file', str(goal), '--targets', 'dsh,claude_code,zcode',
         '--working-directory', str(ctx['repo']), '--dry-run'])
    log = _log(ctx, 'launch-dry-run', argv, proc, err)
    if not (proc and proc.returncode == 0 and body and body.get('ok')):
        rows.append(_row('core.launch', 'FAIL', 'launch dry-run failed', log))
        return None
    data = body.get('data') or dict()
    launch_id = data.get('launch_id')
    states = data.get('states') or dict()
    launch_path = home / 'input' / 'launches' / str(launch_id) / 'launch.json'
    launch = json.loads(launch_path.read_text(encoding='utf-8'))
    prompt = str(launch.get('entry_prompt') or '')
    problems = []
    if 'dsh' in states:
        problems.append('initiator dsh must be excluded')
    if states.get('claude_code') != 'DRY_RUN':
        problems.append('claude_code state=%r' % states.get('claude_code'))
    if not prompt.startswith('/agent-swarm '):
        problems.append('entry_prompt must start with /agent-swarm')
    if str(ctx['goal']).strip() not in prompt:
        problems.append('entry_prompt lost the original goal text')
    if '--join' in prompt:
        problems.append('entry_prompt carries a join token')
    if not str(launch.get('goal_sha256') or '').startswith('sha256:'):
        problems.append('goal_sha256 missing')
    rows.append(_row('core.launch', 'FAIL' if problems else 'PASS',
                     '; '.join(problems) if problems else
                     'dry-run excludes initiator and forwards the original goal',
                     log))
    if problems:
        return None
    return goal


def _broker_modules(ctx):
    scripts = str(pathlib.Path(ctx['repo']) / 'scripts')
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    from input import broker
    from input.contract import DispatchResult, DispatchState
    return broker, DispatchResult, DispatchState


def check_join_regression(ctx, rows, goal):
    home = pathlib.Path(ctx['home'])
    broker, DispatchResult, DispatchState = _broker_modules(ctx)
    import swarmlib as lib
    unit_ok = lib.same_client('claude_code', 'claude-code') and lib.same_client(
        'claude_code', 'CLAUDE_CODE')
    rows.append(_row('core.same_client', 'PASS' if unit_ok else 'FAIL',
                     'claude_code == claude-code == CLAUDE_CODE' if unit_ok else
                     'same_client normalization is broken'))

    proc, body, argv, err = _cli(
        ctx, 'swarm.py',
        ['launch', '--client', 'dsh', '--agent', 'A-dsh-host',
         '--goal-file', str(goal), '--targets', 'claude_code',
         '--working-directory', str(ctx['repo']), '--dry-run'])
    log = _log(ctx, 'join-launch', argv, proc, err)
    if not (proc and proc.returncode == 0 and body and body.get('ok')):
        rows.append(_row('core.join_detection', 'FAIL',
                         'could not create join launch', log))
        return None
    launch_id = str((body.get('data') or dict()).get('launch_id'))

    proc2, body2, argv2, err2 = _cli(
        ctx, 'discover_project.py',
        ['enter', '--goal-file', str(goal), '--agent', 'A-smoke-joined',
         '--client', 'claude-code'], timeout=120)
    log2 = _log(ctx, 'join-enter', argv2, proc2, err2)
    entered = (proc2 is not None and proc2.returncode == 0
               and body2 is not None and body2.get('ok'))
    project_id = (body2.get('data') or dict()).get('project_id') if body2 else None
    if not entered:
        rows.append(_row('core.join_detection', 'FAIL',
                         'goal-forwarding enter failed', log2))
        return None

    def _init(self, spec, config):
        self.client_id = spec.client_id

    def _dispatch(self, launch_ctx):
        return DispatchResult(self.client_id, DispatchState.SENT,
                              'fake adapter: prompt sent (no real client)')

    fake = type('FakeAdapter', (), dict(__init__=_init, dispatch=_dispatch))
    try:
        result = broker.dispatch_launch(home, launch_id, cfg=None, dry_run=False,
                                        verify=True, verify_timeout=8,
                                        adapter_classes=dict(claude_code=fake))
    except Exception as exc:
        rows.append(_row('core.join_detection', 'FAIL',
                         'dispatch crashed: %s' % exc))
        return launch_id
    states = result.get('states') or dict()
    state = states.get('claude_code')
    dispatch_log = home / 'evidence' / 'join-dispatch.log'
    dispatch_log.write_text(json.dumps(result, ensure_ascii=False, indent=2) + chr(10),
                            encoding='utf-8')
    ok = state == 'JOINED'
    rows.append(_row('core.join_detection', 'PASS' if ok else 'FAIL',
                     ('claude_code JOINED despite event client claude-code (project %s)'
                      % project_id) if ok else 'expected JOINED, got %r' % state,
                     str(dispatch_log)))
    return launch_id


def check_guards(ctx, rows, launch_id):
    home = pathlib.Path(ctx['home'])
    if launch_id:
        proc, body, argv, err = _cli(
            ctx, 'swarm.py',
            ['input', 'join', '--launch', launch_id,
             '--agent', 'A-smoke-wrong', '--client', 'claude_code',
             '--working-directory', str(home)])
        log = _log(ctx, 'guard-workdir', argv, proc, err)
        code = _error_code(body)
        ok = (proc is not None and proc.returncode == 3
              and code == 'INPUT_WORKDIR_MISMATCH')
        rows.append(_row('core.workdir_guard', 'PASS' if ok else 'FAIL',
                         'INPUT_WORKDIR_MISMATCH (exit 3)' if ok else
                         'expected INPUT_WORKDIR_MISMATCH/3, got %r/%s'
                         % (code, proc.returncode if proc is not None else None),
                         log))
    proc, body, argv, err = _cli(
        ctx, 'swarm.py',
        ['input', 'status', '--launch', 'L-19700101-000000-abcdef'])
    log = _log(ctx, 'guard-missing-launch', argv, proc, err)
    code = _error_code(body)
    ok = (proc is not None and proc.returncode == 4
          and code == 'INPUT_LAUNCH_NOT_FOUND')
    rows.append(_row('core.missing_launch', 'PASS' if ok else 'FAIL',
                     'INPUT_LAUNCH_NOT_FOUND (exit 4)' if ok else
                     'expected INPUT_LAUNCH_NOT_FOUND/4, got %r/%s'
                     % (code, proc.returncode if proc is not None else None),
                     log))


def run(ctx):
    rows = []
    check_upstream(ctx, rows)
    if not check_setup(ctx, rows):
        return rows
    goal = check_launch(ctx, rows)
    if goal is None:
        return rows
    launch_id = check_join_regression(ctx, rows, goal)
    check_guards(ctx, rows, launch_id)
    return rows
