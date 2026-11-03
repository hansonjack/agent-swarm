"""Optional Chromium DevTools Protocol input backend.

Electron/Chromium clients often do not expose their composer through Windows
UI Automation.  If the client is started with ``--remote-debugging-port`` this
module can focus/set the composer via DOM and click its send button.

Dependencies are optional: ``requests`` (or stdlib urllib) and
``websocket-client``.  Core swarm remains stdlib-only.
"""

from __future__ import annotations

import json
import re
import time
import urllib.request

import swarmlib as lib

try:  # optional
    import websocket  # type: ignore
except Exception:  # pragma: no cover
    websocket = None


def available() -> bool:
    return websocket is not None


def dependency_error():
    return lib.SwarmError(
        "INPUT_DEPENDENCY_MISSING",
        "CDP injection requires the optional 'websocket-client' package "
        "(pip install websocket-client)",
        lib.EXIT_POLICY, {"dependency": "websocket-client"})


def _http_json(port: int, path: str, timeout=3.0):
    url = "http://127.0.0.1:%d%s" % (int(port), path)
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise lib.SwarmError(
            "INPUT_CDP_UNAVAILABLE",
            "cannot reach Chromium remote debugging on 127.0.0.1:%s: %s"
            % (port, exc), lib.EXIT_POLICY, {"port": port}) from exc


def list_targets(port: int):
    targets = _http_json(port, "/json")
    return targets if isinstance(targets, list) else []


def find_target(port: int, title_regex: str = "", url_regex: str = ""):
    title_pattern = re.compile(title_regex, re.I) if title_regex else None
    url_pattern = re.compile(url_regex, re.I) if url_regex else None
    pages = [item for item in list_targets(port)
             if item.get("type") == "page" and item.get("webSocketDebuggerUrl")]
    for item in pages:
        if title_pattern and not title_pattern.search(item.get("title") or ""):
            continue
        if url_pattern and not url_pattern.search(item.get("url") or ""):
            continue
        return item
    # Fall back to the first page only when no filter was requested; a caller
    # that explicitly matched a title/url must not silently inject elsewhere.
    if title_pattern is not None or url_pattern is not None:
        return None
    return pages[0] if pages else None


class _CDP:
    def __init__(self, ws_url: str, timeout=10):
        if websocket is None:
            raise dependency_error()
        self.ws = websocket.create_connection(ws_url, timeout=timeout)
        self.seq = 0

    def call(self, method: str, params: dict | None = None):
        self.seq += 1
        message = {"id": self.seq, "method": method, "params": params or {}}
        self.ws.send(json.dumps(message))
        while True:
            raw = self.ws.recv()
            if not raw:
                raise lib.SwarmError("INPUT_CDP_ERROR",
                                     "CDP socket closed", lib.EXIT_INTERNAL)
            try:
                payload = json.loads(raw)
            except ValueError:
                continue
            if payload.get("id") == self.seq:
                if "error" in payload:
                    raise lib.SwarmError(
                        "INPUT_CDP_ERROR",
                        "CDP %s failed: %s" % (method, payload["error"]),
                        lib.EXIT_INTERNAL, {"method": method})
                return payload.get("result") or {}

    def evaluate(self, expression: str):
        result = self.call("Runtime.evaluate", {
            "expression": expression,
            "returnByValue": True,
            "awaitPromise": True,
        })
        return (result.get("result") or {}).get("value")

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


def probe(port: int, title_regex="", url_regex=""):
    if not available():
        return {"available": False, "reason": "websocket-client missing",
                "targets": []}
    targets = list_targets(port)
    target = find_target(port, title_regex, url_regex)
    if target is None:
        return {"available": True, "targets": targets, "target": None}
    cdp = _CDP(target["webSocketDebuggerUrl"])
    try:
        candidates = cdp.evaluate("""
(() => {
  const nodes = [...document.querySelectorAll(
    'textarea, input[type="text"], input:not([type]), [contenteditable="true"]'
  )];
  return nodes.map((el, i) => ({
    index: i,
    tag: el.tagName,
    id: el.id || '',
    name: el.getAttribute('name') || '',
    placeholder: el.getAttribute('placeholder') || '',
    contenteditable: el.isContentEditable === true,
    visible: !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length)
  }));
})()
""")
        return {"available": True, "targets": targets, "target": target,
                "inputs": candidates or []}
    finally:
        cdp.close()


def inject(port: int, prompt: str, title_regex="", url_regex="",
           input_index: int | None = None):
    if not available():
        raise dependency_error()
    target = find_target(port, title_regex, url_regex)
    if target is None:
        raise lib.SwarmError("INPUT_CDP_TARGET_NOT_FOUND",
                             "no Chromium page target matches",
                             lib.EXIT_NOT_FOUND,
                             {"port": port, "title_regex": title_regex})
    cdp = _CDP(target["webSocketDebuggerUrl"])
    try:
        expression = """
(() => {
  const prompt = %s;
  const idx = %s;
  let nodes = [...document.querySelectorAll(
    'textarea, input[type="text"], input:not([type]), [contenteditable="true"]'
  )];
  let visible = nodes.filter(el => !!(el.offsetWidth || el.offsetHeight ||
                                    el.getClientRects().length));
  nodes = visible.length ? visible : nodes;
  let el = idx === null ? nodes[0] : nodes[idx];
  if (!el) return {ok:false, reason:'input-not-found'};
  el.focus();
  if (el.isContentEditable) {
    el.innerText = prompt;
    el.dispatchEvent(new InputEvent('input', {bubbles:true, inputType:'insertText', data:prompt}));
  } else {
    const proto = el.tagName === 'TEXTAREA'
      ? window.HTMLTextAreaElement.prototype
      : window.HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, 'value');
    if (setter && setter.set) setter.set.call(el, prompt);
    else el.value = prompt;
    el.dispatchEvent(new Event('input', {bubbles:true}));
    el.dispatchEvent(new Event('change', {bubbles:true}));
  }
  // Prefer a visible enabled button near the composer; fall back to Enter.
  const buttons = [...document.querySelectorAll(
    'button, [role="button"], [data-testid*="send"], [aria-label*="send" i], [aria-label*="发送"]'
  )];
  const button = buttons.find(b => !b.disabled &&
    (b.innerText || b.getAttribute('aria-label') || '').match(/send|发送|submit/i));
  if (button) { button.click(); return {ok:true, mode:'button'}; }
  el.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter', code:'Enter',
    keyCode:13, which:13, bubbles:true, cancelable:true}));
  return {ok:true, mode:'enter'};
})()
""" % (json.dumps(prompt), "null" if input_index is None else int(input_index))
        result = cdp.evaluate(expression)
        if not result or not result.get("ok"):
            raise lib.SwarmError(
                "INPUT_CDP_INJECT_FAILED",
                "CDP could not find/insert into a composer: %s"
                % (result or {}), lib.EXIT_CONFLICT, {"port": port})
        return result
    finally:
        cdp.close()
