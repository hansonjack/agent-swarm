"""Shared CLI adapter flow: start the client's command with the short entry
prompt and verify the shared join ack.

CLI argument shapes differ per client; the adapter module only declares a
default command and the config supplies ``arguments``/``stdin`` once verified.
No shell=True is ever used.
"""

from __future__ import annotations

import hashlib
import os
import pathlib
import re
import shutil
import subprocess
import time

import swarmlib as lib
from .contract import (
    CapabilityReport, ClientKind, DispatchResult, DispatchState, InputAdapter,
)
from . import launch_store


def _launch_suffix(launch_id):
    """launch id 的确定性短后缀，两个启动器共用同一算法。

    sha256 前 12 位，保证不同 launch id 得到不同 agent id；同一 launch id
    永远得到同一值。实测两个并发 CLI 会话都叫 A-claude-code-cli 时，后者的
    renew 会把前者的 claim 顶掉（LEASE_LOST）。
    """
    return hashlib.sha256(str(launch_id or "").encode("utf-8")).hexdigest()[:12]


def _agent_id_for(client_id, launch_id):
    """Derive the per-launch child agent id exactly like the JS launcher does.

    console-plugin/host/drivers.js cliAgentId uses the same slug + sha256
    suffix, so the Python adapter and the console host agree for one launch id
    while two concurrent launches get distinct agent identities.
    """
    slug = re.sub(r"[^a-z0-9]+", "-", str(client_id or "").lower()).strip("-")
    return "A-%s-cli-%s" % (slug or "cli", _launch_suffix(launch_id))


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
            # Parity with the JS launcher (console-plugin/host/drivers.js
            # injectViaCli): the skill uses these as defaults for --client /
            # --agent so the child cannot self-report a wrong identity.
            "AGENT_SWARM_CLIENT": lib.normalize_client(self.client_id),
            "AGENT_SWARM_AGENT": _agent_id_for(self.client_id, ctx.launch_id),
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
