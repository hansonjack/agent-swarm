"""Shared desktop UI Automation adapter flow.

Client modules only declare stable identity/defaults.  Window discovery,
foreground handling, input injection, blocker detection and diagnostics are
shared here so a client fix does not fork the whole automation pipeline.
"""

from __future__ import annotations

import os
import pathlib
import re
import subprocess
import time

import swarmlib as lib
from .contract import (
    CapabilityReport, ClientKind, DispatchResult, DispatchState, InputAdapter,
)
from . import cdp, detect, launch_store, windows_uia


class DesktopAdapter(InputAdapter):
    kind = ClientKind.DESKTOP
    default_process_names = ()
    default_title_regex = ""
    default_control_types = ("Edit", "Document")
    default_input_name_regex = ""

    def method(self):
        return str(self.spec.input.get("method") or "uia").lower()

    def cdp_port(self):
        value = self.spec.input.get("cdp_port")
        try:
            return int(value) if value else None
        except (TypeError, ValueError):
            return None

    # -- capability ---------------------------------------------------------
    def capability(self) -> CapabilityReport:
        detected = detect.detect_client(self.client_id)
        if self.method() == "cdp":
            if not cdp.available():
                return CapabilityReport(False, self.spec.adapter, self.kind,
                                        "CDP dependency missing (websocket-client)",
                                        {"detected": detected})
            port = self.cdp_port()
            if not port:
                return CapabilityReport(False, self.spec.adapter, self.kind,
                                        "cdp_port is not configured",
                                        {"detected": detected})
            try:
                target = cdp.find_target(
                    port, str(self.spec.input.get("cdp_title_regex") or ""))
            except lib.SwarmError as exc:
                return CapabilityReport(False, self.spec.adapter, self.kind,
                                        exc.message, {"detected": detected})
            if target is None:
                return CapabilityReport(False, self.spec.adapter, self.kind,
                                        "no matching CDP page target",
                                        {"detected": detected, "port": port})
            return CapabilityReport(True, self.spec.adapter, self.kind, "",
                                    {"detected": detected, "cdp_port": port,
                                     "target": target.get("title")})
        if not detected.get("detected"):
            # A running window is stronger evidence than an install-path probe:
            # DSH ships as "DeepSeek Harness.exe" and AutoClaw as
            # "AutoClaw2.exe", neither found by the default candidate scan.
            if not windows_uia.available():
                return CapabilityReport(
                    False, self.spec.adapter, self.kind,
                    "not installed or executable not found",
                    {"detected": detected})
            window = windows_uia.find_window(
                self.window_process_names(), self.window_title_regex())
            if window is None:
                return CapabilityReport(
                    False, self.spec.adapter, self.kind,
                    "not installed or executable not found",
                    {"detected": detected})
            return CapabilityReport(True, self.spec.adapter, self.kind, "",
                                    {"detected": detected,
                                     "window": repr(window)})
        if not windows_uia.available():
            return CapabilityReport(
                False, self.spec.adapter, self.kind,
                "UI Automation dependency missing (install uiautomation)",
                {"detected": detected, "dependency": "uiautomation"})
        window = windows_uia.find_window(
            self.window_process_names(), self.window_title_regex())
        if window is None:
            return CapabilityReport(
                False, self.spec.adapter, self.kind,
                "no matching window is currently open",
                {"detected": detected})
        return CapabilityReport(True, self.spec.adapter, self.kind, "",
                                {"detected": detected, "window": repr(window)})

    def window_process_names(self):
        return tuple(self.spec.window.get("process_names")
                     or self.default_process_names)

    def window_title_regex(self):
        return str(self.spec.window.get("title_regex")
                   or self.default_title_regex)

    def selectors(self):
        value = dict(self.spec.input.get("selectors") or {})
        value.setdefault("control_types", list(self.default_control_types))
        if self.default_input_name_regex:
            value.setdefault("name_regex", self.default_input_name_regex)
        return value

    # -- probe --------------------------------------------------------------
    def probe(self) -> dict:
        report = self.capability()
        data = {"client_id": self.client_id, "kind": self.kind,
                "capability": report.to_dict()}
        if not report.available:
            return data
        if self.method() == "cdp":
            port = self.cdp_port()
            try:
                data["cdp"] = cdp.probe(
                    port, str(self.spec.input.get("cdp_title_regex") or ""),
                    str(self.spec.input.get("cdp_url_regex") or ""))
            except lib.SwarmError as exc:
                data["error"] = {"code": exc.code, "message": exc.message}
            return data
        try:
            window = windows_uia.find_window(
                self.window_process_names(), self.window_title_regex())
            control = windows_uia.find_input(window, self.selectors())
            data["window"] = {"title": window.title, "pid": window.process_id,
                              "process": window.process_name,
                              "exe": window.executable}
            data["input_control"] = (repr(control) if control is not None
                                     else None)
            data["tree"] = windows_uia.tree_dump(window, limit=120)
        except lib.SwarmError as exc:
            data["error"] = {"code": exc.code, "message": exc.message}
        return data

    # -- dispatch -----------------------------------------------------------
    def dispatch(self, ctx) -> DispatchResult:
        if ctx.dry_run:
            return DispatchResult(self.client_id, DispatchState.DRY_RUN,
                                  "dry-run: entry prompt not sent",
                                  details={"prompt": ctx.entry_prompt})
        if self.method() == "cdp":
            return self._dispatch_cdp(ctx)
        try:
            report = self.capability()
            if not report.available:
                # A missing dependency / closed window is a per-client skip,
                # never a broker-wide failure.
                return DispatchResult(self.client_id, DispatchState.SKIP_UNSUPPORTED,
                                      report.reason, error=report.reason,
                                      details=report.details)
            selectors = self.selectors()
            method = str(self.spec.input.get("method") or "uia").lower()
            if (method != "keyboard"
                    and not selectors.get("automation_ids")
                    and not selectors.get("name_regex")
                    and not bool((self.config.get("input") or {}).get(
                        "allow_heuristic_input", False))):
                return DispatchResult(
                    self.client_id, DispatchState.SKIP_UNSUPPORTED,
                    "input selectors are not configured; run probe and set "
                    "input.selectors.automation_ids/name_regex",
                    error="INPUT_SELECTOR_REQUIRED")
            window = windows_uia.find_window(
                self.window_process_names(), self.window_title_regex())
            if window is None:
                launched = self._launch_missing(ctx)
                if launched:
                    deadline = time.monotonic() + 20
                    while time.monotonic() < deadline:
                        time.sleep(0.5)
                        window = windows_uia.find_window(
                            self.window_process_names(), self.window_title_regex())
                        if window:
                            break
                if window is None:
                    return DispatchResult(
                        self.client_id, DispatchState.FAILED,
                        "matching window not found", error="WINDOW_NOT_FOUND",
                        details={"process_names": list(self.window_process_names())})
            method = str(self.spec.input.get("method") or "uia").lower()
            control = None
            if method != "keyboard":
                control = windows_uia.find_input(window, self.selectors())
                if control is None:
                    diagnostic = windows_uia.write_diagnostic(
                        ctx.home, self.client_id,
                        {"reason": "input control not found", "probe": self.probe()})
                    return DispatchResult(
                        self.client_id, DispatchState.SKIP_UNSUPPORTED,
                        "input control not found; selectors need probing",
                        error="INPUT_CONTROL_NOT_FOUND",
                        details={"diagnostic": diagnostic})
            # Bring the verified window forward, then inject.
            try:
                window.native.SetFocus()
            except Exception:
                pass
            focused = windows_uia.focus_window(window)
            if not focused:
                return DispatchResult(
                    self.client_id, DispatchState.BLOCKED_USER_ACTION,
                    "could not bring the verified window to the foreground",
                    error="WINDOW_NOT_FOREGROUND")
            previous_clipboard = windows_uia.get_clipboard_text()
            if method == "keyboard":
                shortcut = self.spec.input.get("new_task_shortcut")
                if shortcut:
                    windows_uia.send_keys(str(shortcut))
                    time.sleep(0.8)
                points = self.spec.input.get("click_points")
                if not points:
                    ratio = self.spec.input.get("click_ratio") or [0.5, 0.9]
                    points = [ratio]
                for point in points:
                    try:
                        rx, ry = float(point[0]), float(point[1])
                    except (TypeError, ValueError, IndexError):
                        continue
                    if not windows_uia.click_relative(window, rx, ry):
                        return DispatchResult(self.client_id,
                                              DispatchState.FAILED,
                                              "could not click the input area",
                                              error="INPUT_CLICK_FAILED")
                if not shortcut:
                    windows_uia.send_keys("{Ctrl}a")
                    time.sleep(0.05)
                    windows_uia.send_keys("{DELETE}")
                if not windows_uia.set_clipboard_text(ctx.entry_prompt):
                    return DispatchResult(self.client_id, DispatchState.FAILED,
                                          "could not set clipboard",
                                          error="CLIPBOARD_ERROR")
                windows_uia.paste_clipboard(previous_clipboard)
            elif method == "clipboard":
                if not windows_uia.set_clipboard_text(ctx.entry_prompt):
                    return DispatchResult(self.client_id, DispatchState.FAILED,
                                          "could not set clipboard",
                                          error="CLIPBOARD_ERROR")
                windows_uia.paste_clipboard(previous_clipboard)
            else:
                try:
                    windows_uia.set_text(control, ctx.entry_prompt)
                except lib.SwarmError:
                    if not windows_uia.set_clipboard_text(ctx.entry_prompt):
                        raise
                    windows_uia.paste_clipboard(previous_clipboard)
            windows_uia.press_enter()
            return DispatchResult(
                self.client_id, DispatchState.SENT,
                "entry prompt submitted; waiting for shared join ack",
                details={"method": method, "window": repr(window),
                         "prompt": ctx.entry_prompt})
        except lib.SwarmError as exc:
            diagnostic = None
            try:
                diagnostic = windows_uia.write_diagnostic(
                    ctx.home, self.client_id,
                    {"error": {"code": exc.code, "message": exc.message}})
            except Exception:
                pass
            return DispatchResult(self.client_id, DispatchState.FAILED,
                                  exc.message, error=exc.code,
                                  details=dict(exc.details or {},
                                               diagnostic=diagnostic))
        except Exception as exc:  # never let one client crash the broker
            return DispatchResult(self.client_id, DispatchState.FAILED,
                                  "%s: %s" % (type(exc).__name__, exc),
                                  error="INPUT_INTERNAL")

    # -- verification -------------------------------------------------------
    def verify(self, ctx, timeout=None):
        seconds = float(timeout or self.spec.verify.get("timeout_seconds") or 0)
        ack = launch_store.wait_ack(ctx.home, ctx.launch_id, self.client_id,
                                    timeout=seconds)
        return DispatchState.JOINED if ack else DispatchState.INPUT_UNCERTAIN

    def _dispatch_cdp(self, ctx) -> DispatchResult:
        if not cdp.available():
            return DispatchResult(self.client_id, DispatchState.SKIP_UNSUPPORTED,
                                  "CDP dependency missing (websocket-client)",
                                  error="INPUT_DEPENDENCY_MISSING")
        port = self.cdp_port()
        if not port:
            return DispatchResult(self.client_id, DispatchState.SKIP_UNSUPPORTED,
                                  "cdp_port is not configured",
                                  error="INPUT_CDP_NOT_CONFIGURED")
        title = str(self.spec.input.get("cdp_title_regex") or "")
        url = str(self.spec.input.get("cdp_url_regex") or "")
        prompt = ctx.entry_prompt
        template = self.spec.input.get("prompt_template")
        if template:
            # Doubao (and similar chat-first clients) cannot parse
            # "/agent-swarm --join"; they need a natural-language instruction
            # that names the skill explicitly.
            prompt = str(template)
            for key, value in (("{launch_id}", ctx.launch_id),
                               ("{working_directory}", str(ctx.working_directory or "")),
                               ("{goal_file}", str(ctx.goal_file)),
                               ("{entry}", ctx.entry_prompt)):
                prompt = prompt.replace(key, value)
        try:
            pre_click = self.spec.input.get("pre_click_texts") or []
            if pre_click:
                cdp.click_texts(port, [str(item) for item in pre_click], title, url)
            target = cdp.find_target(port, title, url)
        except lib.SwarmError:
            target = None
        if target is None and self._launch_missing(ctx):
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                time.sleep(0.5)
                try:
                    target = cdp.find_target(port, title, url)
                except lib.SwarmError:
                    target = None
                if target is not None:
                    break
        pre_inject = self.spec.input.get("pre_inject_texts") or []
        if pre_inject:
            # Some clients restore the last artifact/session view on startup;
            # clicking "新建任务" first guarantees a writable composer.
            try:
                cdp.click_texts(port, [str(item) for item in pre_inject], title, url)
                time.sleep(1.5)
            except lib.SwarmError:
                pass
        try:
            result = cdp.inject(
                port, prompt, title_regex=title, url_regex=url,
                input_index=self.spec.input.get("cdp_input_index"))
        except lib.SwarmError as exc:
            return DispatchResult(self.client_id, DispatchState.FAILED,
                                  exc.message, error=exc.code,
                                  details=dict(exc.details or {}))
        return DispatchResult(
            self.client_id, DispatchState.SENT,
            "CDP composer submitted; waiting for shared join ack",
            details={"method": "cdp", "port": port, "cdp_result": result,
                     "prompt": prompt})

    # -- optional launch -----------------------------------------------------
    def _launch_missing(self, ctx=None) -> bool:
        if not bool(self.spec.raw.get("launch_missing")
                    or (self.spec.launch or {}).get("launch_missing")):
            return False
        executable = str((self.spec.launch or {}).get("executable") or "")
        if not executable or not pathlib.Path(executable).is_file():
            return False
        args = [str(item) for item in (self.spec.launch or {}).get("arguments") or []]
        if bool((self.spec.launch or {}).get("restart_existing")):
            # A client started without --remote-debugging-port cannot be
            # injected into; restart it with the configured CDP args.
            window = (self.spec.raw or {}).get("window") or {}
            for name in window.get("process_names") or []:
                subprocess.run(["taskkill", "/IM", str(name), "/T", "/F"],
                               capture_output=True, text=True,
                               errors="replace")
            time.sleep(2.0)
        if ctx is not None:
            values = {
                "{working_directory}": str(ctx.working_directory or ""),
                "${PROJECT_ROOT}": str(ctx.working_directory or ""),
                "{goal_file}": str(ctx.goal_file),
                "{launch_id}": ctx.launch_id,
            }
            replaced = []
            for item in args:
                for key, value in values.items():
                    item = item.replace(key, value)
                replaced.append(item)
            args = replaced
            cwd = (self.spec.launch or {}).get("working_directory")
            cwd = str(cwd or ctx.working_directory or ctx.home)
            cwd = (cwd.replace("${PROJECT_ROOT}", str(ctx.working_directory or ""))
                   .replace("{working_directory}", str(ctx.working_directory or "")))
        else:
            cwd = str((self.spec.launch or {}).get("working_directory") or "")
        try:
            # DSH exports ELECTRON_RUN_AS_NODE=1 for its own subprocesses; if
            # that leaks into an Electron client launch the app starts as plain
            # Node and exits immediately (observed with WorkBuddy). Strip it.
            env = dict(os.environ)
            env.pop("ELECTRON_RUN_AS_NODE", None)
            subprocess.Popen([executable] + args, cwd=cwd or None,
                             env=env, close_fds=True)
            return True
        except OSError:
            return False
