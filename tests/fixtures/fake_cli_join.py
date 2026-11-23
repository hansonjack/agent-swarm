"""Fake CLI for the input-automation smoke test.

It behaves like a launched CLI agent: it reads the entry prompt from -p,
records the launcher environment, then joins the shared project through the
normal discover_project.py enter path. No LLM is involved.
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys

SELECTED_ENV = (
    "AGENT_SWARM_HOME",
    "AGENT_SWARM_LAUNCH_ID",
    "AGENT_SWARM_GOAL_FILE",
    "AGENT_SWARM_ENTRY_PROMPT",
    "AGENT_SWARM_CLIENT",
    "AGENT_SWARM_AGENT",
    "AGENT_SWARM_PROJECT",
    "AGENT_SWARM_WORKDIR",
)


def parse_prompt(argv):
    if "-p" in argv:
        index = argv.index("-p")
        if index + 1 in range(1, len(argv)):
            return argv[index + 1]
    return os.environ.get("AGENT_SWARM_ENTRY_PROMPT", "")


def record_path():
    explicit = os.environ.get("FAKE_CLI_RECORD")
    if explicit:
        return pathlib.Path(explicit)
    home = os.environ.get("AGENT_SWARM_HOME") or "."
    return pathlib.Path(home) / "fake-cli-record.json"


def write_record(record):
    path = record_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    pathlib.Path(str(path) + ".done").write_text("done", encoding="utf-8")


def main():
    argv = sys.argv[1:]
    prompt = parse_prompt(argv)
    record = {
        "argv": sys.argv,
        "prompt": prompt,
        "env": {key: os.environ.get(key) for key in SELECTED_ENV},
        "enter": None,
    }
    home = os.environ.get("AGENT_SWARM_HOME")
    goal_file = os.environ.get("AGENT_SWARM_GOAL_FILE")
    client = os.environ.get("AGENT_SWARM_CLIENT") or "claude_code"
    agent = os.environ.get("AGENT_SWARM_AGENT") or "A-claude-code-fake-cli"
    if not home or not goal_file:
        record["error"] = "missing AGENT_SWARM_HOME or AGENT_SWARM_GOAL_FILE"
        write_record(record)
        return 2
    repo = pathlib.Path(__file__).resolve().parents[2]
    command = [
        sys.executable,
        str(repo / "scripts" / "discover_project.py"),
        "enter",
        "--home", home,
        "--goal-file", goal_file,
        "--agent", agent,
        "--client", client,
        "--json",
    ]
    try:
        completed = subprocess.run(
            command, cwd=str(repo), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=60,
        )
        record["enter"] = {
            "command": command,
            "exit_code": completed.returncode,
            "stdout": completed.stdout[-4000:],
            "stderr": completed.stderr[-4000:],
        }
    except Exception as exc:
        record["enter"] = {"command": command, "exit_code": -1, "error": repr(exc)}
    write_record(record)
    return 0 if (record.get("enter") or {}).get("exit_code") == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
