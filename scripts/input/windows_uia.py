"""Optional Windows UI Automation backend.

Live desktop injection requires one of the optional packages
``uiautomation`` (preferred) or ``pywinauto``.  The rest of swarm remains
stdlib-only; when neither package is available desktop adapters return
``INPUT_DEPENDENCY_MISSING``/``SKIP_UNSUPPORTED`` and the user can still use
clipboard/manual fallback.

The backend is intentionally thin; selectors and per-client behaviour live in
``input/adapters`` and the client config.  All public methods raise
``lib.SwarmError`` so the broker can record a structured failure per client.
"""

from __future__ import annotations

import pathlib
import re
import time

import swarmlib as lib

try:  # optional dependency; never required by core swarm
    import uiautomation as _auto  # type: ignore
except Exception:  # pragma: no cover - dependency is optional
    _auto = None


def available() -> bool:
    return _auto is not None


def dependency_error():
    return lib.SwarmError(
        "INPUT_DEPENDENCY_MISSING",
        "desktop UI Automation requires the optional 'uiautomation' package "
        "(pip install uiautomation); CLI adapters and manual/clipboard "
        "fallback still work",
        lib.EXIT_POLICY,
        {"dependency": "uiautomation"})


def _require():
    if _auto is None:
        raise dependency_error()


class WindowRef:
    def __init__(self, native, process_id=None, title="", process_name="",
                 executable=""):
        self.native = native
        self.process_id = process_id
        self.title = title
        self.process_name = process_name
        self.executable = executable

    def __repr__(self):
        return "WindowRef(pid=%r, title=%r, process=%r)" % (
            self.process_id, self.title, self.process_name)


class ControlRef:
    def __init__(self, native, control_type="", name="", automation_id=""):
        self.native = native
        self.control_type = control_type
        self.name = name
        self.automation_id = automation_id

    def __repr__(self):
        return "ControlRef(type=%r, name=%r, id=%r)" % (
            self.control_type, self.name, self.automation_id)


def _process_info(pid):
    try:
        import psutil  # type: ignore
        proc = psutil.Process(int(pid))
        name = proc.name()
        exe = proc.exe()
        return name, exe
    except Exception:
        return "", ""


def list_windows():
    _require()
    out = []
    try:
        root = _auto.GetRootControl()
        children = root.GetChildren()
    except Exception as exc:
        raise lib.SwarmError("INPUT_UIA_ERROR",
                             "could not enumerate windows: %s" % exc,
                             lib.EXIT_INTERNAL) from exc
    for child in children:
        try:
            title = child.Name or ""
            pid = child.ProcessId
            name, exe = _process_info(pid)
            out.append(WindowRef(child, pid, title, name, exe))
        except Exception:
            continue
    return out


def find_window(process_names=(), title_regex="", title_contains=""):
    names = {str(item).lower() for item in (process_names or []) if item}
    pattern = re.compile(title_regex) if title_regex else None
    for window in list_windows():
        if names and window.process_name.lower() not in names:
            continue
        if pattern is not None and not pattern.search(window.title or ""):
            continue
        if title_contains and title_contains.lower() not in (window.title or "").lower():
            continue
        return window
    return None


def _walk(control, depth=0):
    if depth > 12:
        return
    yield control
    try:
        children = control.GetChildren()
    except Exception:
        children = []
    for child in children:
        yield from _walk(child, depth + 1)


def find_input(window: WindowRef, selectors: dict | None = None):
    _require()
    selectors = selectors or {}
    automation_ids = {str(item) for item in selectors.get("automation_ids") or []}
    name_regex = selectors.get("name_regex") or ""
    pattern = re.compile(name_regex, re.I) if name_regex else None
    control_types = {str(item).lower() for item in
                     (selectors.get("control_types") or ["Edit", "Document"])}
    candidates = []
    for control in _walk(window.native):
        try:
            ctype = str(getattr(control, "ControlTypeName", "") or "")
            aid = str(getattr(control, "AutomationId", "") or "")
            name = str(getattr(control, "Name", "") or "")
        except Exception:
            continue
        if automation_ids and aid in automation_ids:
            return ControlRef(control, ctype, name, aid)
        if pattern is not None and pattern.search(name):
            return ControlRef(control, ctype, name, aid)
        if ctype.lower() in control_types:
            candidates.append(ControlRef(control, ctype, name, aid))
    return candidates[0] if candidates else None


def set_text(control: ControlRef, text: str) -> None:
    _require()
    native = control.native
    for method in ("SetValue",):
        fn = getattr(native, method, None)
        if callable(fn):
            try:
                fn(text)
                return
            except Exception:
                pass
    # Clipboard fallback is handled by desktop_base (with restore); here send keys.
    send_keys(text)


def send_keys(keys: str) -> None:
    _require()
    try:
        _auto.SendKeys(keys)
    except Exception as exc:
        raise lib.SwarmError("INPUT_UIA_ERROR",
                             "SendKeys failed: %s" % exc,
                             lib.EXIT_INTERNAL) from exc


def press_enter() -> None:
    send_keys("{ENTER}")


def get_clipboard_text() -> str:
    """Read CF_UNICODETEXT; returns empty string when unavailable."""
    if not hasattr(__import__("ctypes"), "windll"):  # pragma: no cover - non-Windows
        return ""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    CF_UNICODETEXT = 13
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    if not user32.OpenClipboard(None):
        return ""
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return ""
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            return ""
        try:
            return ctypes.wstring_at(pointer)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def set_clipboard_text(text: str) -> bool:
    if not hasattr(__import__("ctypes"), "windll"):  # pragma: no cover - non-Windows
        return False
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002
    data = str(text or "")
    size = (len(data) + 1) * ctypes.sizeof(ctypes.c_wchar)
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    if not user32.OpenClipboard(None):
        return False
    try:
        if not user32.EmptyClipboard():
            return False
        handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, size)
        if not handle:
            return False
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            kernel32.GlobalFree(handle)
            return False
        try:
            ctypes.memmove(pointer, ctypes.create_unicode_buffer(data),
                           size)
        finally:
            kernel32.GlobalUnlock(handle)
        if not user32.SetClipboardData(CF_UNICODETEXT, handle):
            kernel32.GlobalFree(handle)
            return False
        return True
    finally:
        user32.CloseClipboard()


def paste_clipboard(restore_text: str | None = None) -> None:
    """Send Ctrl+V and optionally restore the previous clipboard."""
    _require()
    send_keys("^v")
    if restore_text is not None:
        time.sleep(0.05)
        set_clipboard_text(restore_text)


def tree_dump(window: WindowRef, limit=200):
    _require()
    rows = []
    for index, control in enumerate(_walk(window.native)):
        if index >= limit:
            break
        try:
            rows.append({
                "depth": index,
                "name": str(getattr(control, "Name", "") or ""),
                "control_type": str(getattr(control, "ControlTypeName", "") or ""),
                "automation_id": str(getattr(control, "AutomationId", "") or ""),
                "class_name": str(getattr(control, "ClassName", "") or ""),
            })
        except Exception:
            continue
    return rows


def diagnostic_dir(home):
    path = pathlib.Path(home) / "input" / "diagnostics"
    path.mkdir(parents=True, exist_ok=True)
    return path


def write_diagnostic(home, client_id: str, payload: dict) -> str:
    directory = diagnostic_dir(home) / client_id
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / ("%s-%s.json" % (client_id, time.strftime("%Y%m%d-%H%M%S")))
    lib.write_json(path, payload)
    return str(path)
