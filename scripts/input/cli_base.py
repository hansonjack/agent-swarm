"""Shared CLI adapter flow: start the client's command with the short entry
prompt and verify the shared join ack.

CLI argument shapes differ per client; the adapter module only declares a
default command and the config supplies ``arguments``/``stdin`` once verified.
No shell=True is ever used.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import time

import swarmlib as lib
from .contract import (
    CapabilityReport, ClientKind, DispatchResult, DispatchState, InputAdapter,
)
from . import launch_store


class CliAdapter(InputAdapter):
    kind = ClientKind.CLI
    default_command = ""
    default_arguments = ()

    def capability(self) -> CapabilityReport:
        command = self.command()
        found = shutil.which(command) if command else None
        if not found:
            return CapabilityReport(
                False, self.spec.adapter, self.kind,
                "command not found on PATH: %r" % command,
                {"command": command})
        return CapabilityReport(True, self.spec.adapter, self.kind, "",
                                {"command": command, "path": found})

    def command(self):
        return str((self.spec.launch or {}).get("command")
                   or self.default_command)

    def arguments(self, ctx):
        args = (self.spec.launch or {}).get("arguments")
        if not isinstance(args, list) or not args:
            args = list(self.default_arguments)
        values = {
            "{entry}": ctx.entry_prompt,
            "{launch_id}": ctx.launch_id,
            "{goal_file}": str(ctx.goal_file),
        }
        out = []
        for item in args:
            value = str(item)
            for key, replacement in values.items():
                value = value.replace(key, replacement)
            out.append(value)
        return out

    def probe(self) -> dict:
        report = self.capability()
        return {"client_id": self.client_id, "kind": self.kind,
                "capability": report.to_dict()}

    def working_directory(self, ctx):
        value = (self.spec.launch or {}).get("working_directory")
        if value:
            value = str(value).replace("${PROJECT_ROOT}", str(ctx.working_directory or ""))
            value = value.replace("{working_directory}", str(ctx.working_directory or ""))
            value = value.replace("{goal_file}", str(ctx.goal_file))
        if not value and ctx.working_directory:
            value = str(ctx.working_directory)
        return str(value or ctx.home)

    def dispatch(self, ctx) -> DispatchResult:
        if ctx.dry_run:
            return DispatchResult(self.client_id, DispatchState.DRY_RUN,
                                  "dry-run: process not started",
                                  details={"command": self.command(),
                                           "arguments": self.arguments(ctx),
                                           "working_directory": self.working_directory(ctx)})
        report = self.capability()
        if not report.available:
            return DispatchResult(self.client_id, DispatchState.SKIP_UNSUPPORTED,
                                  report.reason, error="COMMAND_NOT_FOUND",
                                  details=report.details)
        base = self.command()
        resolved = shutil.which(base) or base
        command = [resolved] + self.arguments(ctx)
        # Windows npm/pip shims are .cmd/.bat files; CreateProcess cannot run
        # them directly.  Use the fixed COMSPEC wrapper instead of shell=True.
        # cmd /c needs the whole command line as one string: a list argv makes
        # Python quote the inner quotes with backslashes, which cmd does not
        # understand ("'C:\Program' is not recognized..." for claude.CMD).
        if os.name == "nt" and str(resolved).lower().endswith((".cmd", ".bat")):
            comspec = os.environ.get("COMSPEC") or "cmd.exe"
            inner = subprocess.list2cmdline([resolved] + self.arguments(ctx))
            command = '%s /d /s /c "%s"' % (comspec, inner)
        env = dict(os.environ)
        launch = ctx.launch
        env.update({
            "AGENT_SWARM_HOME": str(ctx.home),
            "AGENT_SWARM_LAUNCH_ID": ctx.launch_id,
            "AGENT_SWARM_GOAL_FILE": str(ctx.goal_file),
            "AGENT_SWARM_ENTRY_PROMPT": ctx.entry_prompt,
            "AGENT_SWARM_PROJECT": str(launch.get("project_id") or ""),
            "AGENT_SWARM_WORKDIR": self.working_directory(ctx),
        })
        log_path = ctx.launch_dir / ("stdout-%s.log" % self.client_id)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        stdin_mode = subprocess.PIPE if bool(
            (self.spec.launch or {}).get("stdin", True)) else subprocess.DEVNULL
        try:
            log_handle = log_path.open("ab")
            process = subprocess.Popen(
                command,
                cwd=self.working_directory(ctx),
                env=env,
                stdin=stdin_mode,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                close_fds=True,
            )
        except OSError as exc:
            return DispatchResult(self.client_id, DispatchState.FAILED,
                                  "could not start %r: %s" % (command[0], exc),
                                  error="PROCESS_START_FAILED",
                                  details={"command": command})
        if process.stdin is not None:
            try:
                process.stdin.write((ctx.entry_prompt + "\n").encode("utf-8"))
                process.stdin.flush()
                process.stdin.close()
            except (OSError, ValueError):
                pass
        return DispatchResult(
            self.client_id, DispatchState.SENT,
            "process started; waiting for shared join ack",
            details={"pid": process.pid, "command": command,
                     "log": str(log_path), "prompt": ctx.entry_prompt})

    def verify(self, ctx, timeout=None):
        seconds = float(timeout or self.spec.verify.get("timeout_seconds") or 0)
        ack = launch_store.wait_ack(ctx.home, ctx.launch_id, self.client_id,
                                    timeout=seconds)
        return DispatchState.JOINED if ack else DispatchState.INPUT_UNCERTAIN
