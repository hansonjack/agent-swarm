"""Live console host checks (read-only, standard library only).

The running DSH host loads a persisted clients.json whose values can be
older than the deployed code.  This layer only reads the host API and
reports whether the new fields are actually live:

  GET /agent-swarm-console/api/config      config version + retry fields
  GET /agent-swarm-console/api/dispatch/progress  retry attempt fields
  GET /agent-swarm-console/api/ticker      last_status_ms observability

STALE is a deliberate non-FAIL status: an offline or not-yet-restarted
host must be visible in the report without making CI fail.  A check only
reports PASS when the live host proves the new code is loaded.
"""
from __future__ import annotations

import json
import os
import pathlib
import urllib.error
import urllib.request

API_PREFIX = '/agent-swarm-console/api'


def _row(name, status, detail, evidence=''):
    return dict(name=name, status=status, detail=detail, evidence=evidence)


def _base(ctx):
    raw = (ctx.get('base') or os.environ.get('DSH_WEB_URL')
           or 'http://127.0.0.1:61678')
    return str(raw).rstrip('/')


def _get(base, path, timeout=5.0):
    url = base + API_PREFIX + path
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            raw = response.read().decode('utf-8', 'replace')
            return url, response.status, raw, None
    except urllib.error.HTTPError as exc:
        return url, exc.code, '', 'HTTP %s' % exc.code
    except Exception as exc:
        return url, None, '', '%s: %s' % (type(exc).__name__, exc)


def _log(ctx, name, url, status, raw, error):
    path = pathlib.Path(ctx['home']) / 'evidence' / (name + '.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = dict(url=url, http_status=status, error=error)
    if error is None:
        try:
            doc['body'] = json.loads(raw)
        except ValueError:
            doc['body_raw'] = raw[:4000]
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2),
                    encoding='utf-8')
    return str(path)


def _config_body(raw):
    try:
        envelope = json.loads(raw)
    except ValueError:
        return None
    data = envelope.get('data') if isinstance(envelope, dict) else None
    config = data.get('config') if isinstance(data, dict) else None
    return config if isinstance(config, dict) else None


def check_config(ctx, rows):
    base = _base(ctx)
    url, status, raw, error = _get(base, '/config')
    log = _log(ctx, 'live-config', url, status, raw, error)
    if error is not None or status != 200:
        rows.append(_row('live.config', 'SKIP',
                         'host unreachable at %s (%s)' % (url, error), log))
        return None
    config = _config_body(raw)
    if config is None:
        rows.append(_row('live.config', 'STALE',
                         'config response has no data.config', log))
        return None
    clients = config.get('clients') or dict()
    version = config.get('version')
    problems = []
    if version != 4:
        problems.append('CONFIG_VERSION=%r (code expects 4)' % version)
    zcode = clients.get('zcode') or dict()
    if 'retry_attempts' not in zcode:
        problems.append('zcode.retry_attempts missing')
    if 'retry_backoff_ms' not in zcode:
        problems.append('zcode.retry_backoff_ms missing')
    steps = zcode.get('prepare') or []
    optional = any(isinstance(step, dict) and step.get('action') == 'expectText'
                   and step.get('optional') is True for step in steps)
    if not optional:
        problems.append('zcode.prepare lacks optional expectText (persisted old array)')
    dsh = clients.get('dsh') or dict()
    if 'retry_attempts' not in dsh:
        problems.append('dsh.retry_attempts missing')
    detail = '; '.join(problems) if problems else (
        'host v4 config live: retry fields present, prepare code-owned')
    if problems:
        detail += ' -> restart the DSH host to load console-plugin v4'
    rows.append(_row('live.config', 'STALE' if problems else 'PASS', detail, log))
    return config


def check_progress(ctx, rows):
    base = _base(ctx)
    url, status, raw, error = _get(base, '/dispatch/progress')
    log = _log(ctx, 'live-progress', url, status, raw, error)
    if error is not None or status != 200:
        rows.append(_row('live.progress', 'SKIP',
                         'host unreachable at %s (%s)' % (url, error), log))
        return
    try:
        body = json.loads(raw)
    except ValueError:
        body = None
    data = body.get('data') if isinstance(body, dict) else None
    record = data if isinstance(data, dict) else dict()
    if not record.get('found'):
        rows.append(_row('live.progress', 'SKIP',
                         'no dispatch history retained by the host', log))
        return
    clients = record.get('clients') or dict()
    retried = []
    for client_id, entry in clients.items():
        if isinstance(entry, dict) and (entry.get('attempts') is not None
                                        or entry.get('attempt') is not None):
            retried.append(client_id)
    if retried:
        rows.append(_row('live.progress', 'PASS',
                         'retry fields present on: %s' % ','.join(sorted(retried)),
                         log))
    else:
        rows.append(_row('live.progress', 'SKIP',
                         'no retried client in retained history; retry fields not observable yet',
                         log))


def check_ticker(ctx, rows):
    base = _base(ctx)
    url, status, raw, error = _get(base, '/ticker')
    log = _log(ctx, 'live-ticker', url, status, raw, error)
    if error is not None or status != 200:
        rows.append(_row('live.ticker', 'SKIP',
                         'host unreachable at %s (%s)' % (url, error), log))
        return
    try:
        body = json.loads(raw)
    except ValueError:
        body = None
    data = body.get('data') if isinstance(body, dict) else None
    data = data if isinstance(data, dict) else dict()
    if 'last_status_ms' in data:
        rows.append(_row('live.ticker', 'PASS',
                         'ticker exposes last_status_ms=%r' % data.get('last_status_ms'),
                         log))
    else:
        rows.append(_row('live.ticker', 'STALE',
                         'ticker lacks last_status_ms -> restart the DSH host', log))


def run(ctx):
    rows = []
    check_config(ctx, rows)
    check_progress(ctx, rows)
    check_ticker(ctx, rows)
    return rows
