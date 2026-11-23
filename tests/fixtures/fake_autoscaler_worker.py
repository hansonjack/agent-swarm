"""Fake headless CLI worker for autoscaler end-to-end verification (no LLM).

The autoscaler spawns a CLI client with a worker prompt (buildWorkerPrompt). A real
CLI's LLM would read that prompt and run the `discover_project.py enter --role worker`
command. This fake does exactly that mechanically: it extracts the enter command line
from the prompt and executes it, registering a real worker agent + claim on the board.
It records what it did so the test can assert the autoscaler actually spawned workers.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import subprocess
import sys


def parse_prompt(argv):
    if "-p" in argv:
        i = argv.index("-p")
        if i + 1 < len(argv):
            return argv[i + 1]
    return os.environ.get("AGENT_SWARM_ENTRY_PROMPT", "")


def main():
    prompt = parse_prompt(sys.argv[1:])
    home = os.environ.get("AGENT_SWARM_HOME") or "."
    record = {"prompt_head": prompt[:200], "env_client": os.environ.get("AGENT_SWARM_CLIENT"),
              "env_agent": os.environ.get("AGENT_SWARM_AGENT"), "enter": None}
    # 提取 prompt 里的 enter 命令行（以 python scripts/discover_project.py enter 开头）。
    match = re.search(r"(python\s+scripts/discover_project\.py\s+enter[^\n]*)", prompt)
    if not match:
        record["error"] = "no enter command in prompt"
    else:
        import shlex
        # 用 shlex 解析成参数列表 + 无 shell 执行：避免 cmd.exe GBK 代码页把中文 goal 转码坏
        # （shell=True 会让 --goal-text 的中文变 mojibake → enter 匹配到错误项目）。
        argv = shlex.split(match.group(1), posix=True)
        if argv and argv[0] == "python":
            argv[0] = sys.executable
        skill_root = pathlib.Path(__file__).resolve().parents[2]
        try:
            completed = subprocess.run(argv, cwd=str(skill_root),
                                       capture_output=True, text=True, encoding="utf-8",
                                       errors="replace", timeout=60)
            record["enter"] = {"command": argv, "exit_code": completed.returncode,
                               "stdout": completed.stdout[-2000:], "stderr": completed.stderr[-1000:]}
        except Exception as exc:
            record["enter"] = {"command": argv, "exit_code": -1, "error": repr(exc)}
    # 每个 worker 写独立记录（用 env agent id 区分）。
    agent = os.environ.get("AGENT_SWARM_AGENT") or "unknown"
    out = pathlib.Path(home) / ("fake-worker-" + agent + ".json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
