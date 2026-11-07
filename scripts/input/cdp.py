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


def click_texts(port: int, texts, title_regex="", url_regex=""):
    """Click visible buttons/tabs whose text matches one of *texts*.

    Used for clients whose composer only appears after selecting a mode
    (Doubao: 对话 -> 工作). Best effort: missing labels are reported, never
    treated as a successful click.
    """
    if not available():
        raise dependency_error()
    target = find_target(port, title_regex, url_regex)
    if target is None:
        raise lib.SwarmError("INPUT_CDP_TARGET_NOT_FOUND",
                             "no Chromium page target matches",
                             lib.EXIT_NOT_FOUND,
                             {"port": port, "title_regex": title_regex})
    conn = _CDP(target["webSocketDebuggerUrl"])
    clicked = []
    try:
        for text in texts:
            result = conn.evaluate("""
(() => {
  const want = %s;
  const nodes = [...document.querySelectorAll('button,[role="tab"],[role="button"],[role="menuitem"],[role="menuitemradio"],li,div,span')];
  const matches = nodes.filter(e => !e.disabled && !!(e.offsetWidth || e.offsetHeight) &&
    (e.innerText || '').trim() === want);
  if (!matches.length) return {ok:false, reason:'label-not-found'};
  // Prefer the actionable ancestor (li/menuitemradio/button) over the inner
  // label span: clicking a span inside a dropdown item does not select it.
  const actionable = matches.filter(e => /^(BUTTON|LI|A)$/.test(e.tagName) ||
    e.getAttribute('role'));
  const el = actionable.length ? actionable[actionable.length - 1]
                               : matches[matches.length - 1];
  el.click();
  return {ok:true, tag: el.tagName, role: el.getAttribute('role') || ''};
})()
""" % json.dumps(str(text), ensure_ascii=False))
            clicked.append({"text": text, "result": result})
            time.sleep(0.6)
        return {"clicked": clicked}
    finally:
        conn.close()


def inject(port: int, prompt: str, title_regex="", url_regex="",
           input_index: int | None = None, focus_timeout: float = 20.0):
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
        # Framework composers (Lexical/ProseMirror/Slate) ignore a synthetic
        # `input` event with innerText only; the send button stays disabled and
        # Enter does nothing.  Use trusted CDP input: focus the composer, then
        # Input.insertText (real input pipeline), then click a real send button
        # or dispatch a trusted Enter key sequence.
        # A just-launched Electron client may still be booting when the first
        # injection attempt runs (composer not mounted yet). Poll for it instead
        # of failing immediately.
        deadline = time.monotonic() + max(0.0, float(focus_timeout))
        while True:
            focused = cdp.evaluate("""
(() => {
  const nodes = [...document.querySelectorAll(
    'textarea, input[type="text"], input:not([type]), [contenteditable="true"]'
  )];
  const visible = nodes.filter(el => !!(el.offsetWidth || el.offsetHeight ||
                                      el.getClientRects().length));
  const list = visible.length ? visible : nodes;
  const idx = %s;
  const el = idx === null ? list[0] : list[idx];
  if (!el) return {ok:false, reason:'input-not-found'};
  el.focus();
  if (el.isContentEditable) {
    el.innerText = '';
  } else {
    el.value = '';
  }
  return {ok:true, contenteditable: el.isContentEditable === true};
})()
""" % ("null" if input_index is None else int(input_index)))
            if focused and focused.get("ok"):
                break
            if time.monotonic() >= deadline:
                raise lib.SwarmError(
                    "INPUT_CDP_INJECT_FAILED",
                    "CDP could not focus a composer: %s" % (focused or {}),
                    lib.EXIT_CONFLICT, {"port": port})
            time.sleep(0.5)
        cdp.call("Input.insertText", {"text": prompt})
        time.sleep(0.3)
        sent = cdp.evaluate("""
(() => {
  const buttons = [...document.querySelectorAll('button, [role="button"]')]
    .filter(b => !b.disabled && !!(b.offsetWidth || b.offsetHeight));
  const button = buttons.find(b => {
    const label = ((b.getAttribute('aria-label') || '') + ' ' +
                   (b.getAttribute('title') || '') + ' ' +
                   (b.innerText || '')).trim();
    // "提交" must not match: in IDEs it is the Git commit button, not send.
    if (/提交|commit/i.test(label)) return false;
    return /发送|\\bsend\\b|\\bsubmit\\b/i.test(label);
  });
  if (button) { button.click(); return {ok:true, mode:'button'}; }
  return {ok:true, mode:'pending-enter'};
})()
""")
        if not sent or not sent.get("ok"):
            raise lib.SwarmError("INPUT_CDP_INJECT_FAILED",
                                 "CDP send step failed: %s" % (sent or {}),
                                 lib.EXIT_CONFLICT, {"port": port})
        if sent.get("mode") == "button":
            return {"ok": True, "mode": "button"}
        # No labelled send button (icon-only composers like Doubao): trusted
        # Enter key sequence is handled by the page's own key handler.
        for phase in ("keyDown", "char", "keyUp"):
            params = {"type": phase, "key": "Enter", "code": "Enter",
                      "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13}
            if phase == "char":
                params["text"] = "\r"
            cdp.call("Input.dispatchKeyEvent", params)
        return {"ok": True, "mode": "enter"}
    finally:
        cdp.close()
