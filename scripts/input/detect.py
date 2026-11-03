"""Best-effort installed-client detection for the setup wizard.

Detection is advisory: a client can be installed in a non-standard place, and
an exe name match is not proof that UI Automation can reach its input box.
The wizard still asks the user, and ``input test``/``probe`` is authoritative.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import sys

from . import registry


def _candidate_dirs():
    dirs = []
    for env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        value = os.environ.get(env)
        if value:
            dirs.append(pathlib.Path(value))
    local = pathlib.Path(os.environ.get("LOCALAPPDATA", "")) if os.environ.get("LOCALAPPDATA") else None
    if local:
        dirs.extend([local / "Programs", local / "Apps"])
    return [d for d in dirs if d.is_dir()]


def _registry_app_path(exe_name: str):
    if sys.platform != "win32":
        return None
    try:
        import winreg
    except ImportError:  # pragma: no cover - non-Windows
        return None
    roots = [winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE]
    sub = r"Software\Microsoft\Windows\CurrentVersion\App Paths\%s" % exe_name
    for root in roots:
        try:
            with winreg.OpenKey(root, sub) as key:
                value, _kind = winreg.QueryValueEx(key, None)
                if value and pathlib.Path(value).is_file():
                    return str(value)
        except OSError:
            continue
    return None


def _find_desktop(names):
    for name in names:
        found = shutil.which(name)
        if found:
            return found, "PATH"
        if sys.platform == "win32":
            reg = _registry_app_path(name)
            if reg:
                return reg, "App Paths"
            stem = pathlib.Path(name).stem
            for base in _candidate_dirs():
                # Deliberately no recursive Program Files walk: it can take
                # minutes on a real machine.  Check the common one-level
                # vendor/app layouts only; a user can always set the path in
                # the config when detection misses it.
                candidates = [
                    base / name,
                    base / stem / name,
                    base / ("Programs") / stem / name,
                    base / ("Apps") / stem / name,
                    base / ("Programs") / name,
                ]
                for candidate in candidates:
                    if candidate.is_file():
                        return str(candidate), "common path"
    return None, ""


def detect_client(client_id: str) -> dict:
    spec = next((item for item in registry.CLIENT_DEFAULTS
                 if item["id"] == client_id), None)
    if spec is None:
        return {"client_id": client_id, "detected": False, "kind": "",
                "executable": "", "source": "", "detail": "unknown client"}
    if spec["kind"] == "cli":
        for command in spec.get("commands") or []:
            path = shutil.which(command)
            if path:
                return {"client_id": client_id, "detected": True, "kind": "cli",
                        "executable": path, "command": command,
                        "source": "PATH", "detail": ""}
        # OpenCode desktop ships its CLI under %APPDATA%; detect the newest
        # version directory instead of requiring PATH changes.
        if client_id == "opencode":
            appdata = os.environ.get("APPDATA")
            if appdata:
                base = pathlib.Path(appdata) / "ai.opencode.desktop" / "cli"
                if base.is_dir():
                    candidates = sorted(base.glob("*/opencode-cli.exe"),
                                        reverse=True)
                    if candidates:
                        return {"client_id": client_id, "detected": True,
                                "kind": "cli",
                                "executable": str(candidates[0]),
                                "command": "opencode-cli",
                                "source": "OpenCode desktop", "detail": ""}
        return {"client_id": client_id, "detected": False, "kind": "cli",
                "executable": "", "command": (spec.get("commands") or [""])[0],
                "source": "", "detail": "command not found on PATH"}
    executable, source = _find_desktop(spec.get("process_names") or [])
    return {"client_id": client_id, "detected": bool(executable), "kind": "desktop",
            "executable": executable or "", "source": source,
            "detail": "" if executable else "executable not found"}


def detect_all():
    return [detect_client(item["id"]) for item in registry.CLIENT_DEFAULTS]


def capability_hint(client_id: str) -> str:
    report = detect_client(client_id)
    if not report["detected"]:
        return "not installed / not on PATH"
    if report["kind"] == "desktop":
        return "installed; UI Automation capability must be probed"
    return "installed; CLI command %r" % report.get("command")
