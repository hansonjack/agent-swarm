"""Post-install / on-demand client configuration wizard.

The wizard only writes configuration and probes installation.  It never sends
input to a running desktop client; that is the explicit launch step.
"""

from __future__ import annotations

import pathlib
import shutil
import sys

import swarmlib as lib
from . import detect, registry


def _selected_by_detection():
    return [row["client_id"] for row in detect.detect_all() if row.get("detected")]


def _apply_detection(cfg: dict):
    for row in detect.detect_all():
        client_id = row["client_id"]
        value = (cfg.get("clients") or {}).get(client_id)
        if not isinstance(value, dict):
            continue
        launch = value.setdefault("launch", {})
        if row.get("kind") == "cli":
            current = str(launch.get("command") or "")
            if row.get("executable") and (
                    not current or shutil.which(current) is None):
                launch["command"] = row["executable"]
            elif not current:
                launch["command"] = row.get("command") or ""
        elif row.get("executable") and not launch.get("executable"):
            launch["executable"] = row["executable"]
        value["detected"] = bool(row.get("detected"))


def _parse_selection(text: str, ids):
    text = (text or "").strip().lower()
    if not text:
        return []
    if text in ("all", "*"):
        return list(ids)
    if text in ("none", "-"):
        return []
    chosen = set()
    tokens = text.replace(",", " ").split()
    for token in tokens:
        if token.isdigit():
            index = int(token) - 1
            if 0 <= index < len(ids):
                chosen.add(ids[index])
        elif token in ids:
            chosen.add(token)
        elif "-" in token and token.replace("-", "").isdigit():
            start, end = token.split("-", 1)
            for number in range(int(start), int(end) + 1):
                if 0 <= number - 1 < len(ids):
                    chosen.add(ids[number - 1])
    return [client_id for client_id in ids if client_id in chosen]


def _render_rows(rows):
    lines = []
    for index, row in enumerate(rows, start=1):
        mark = "已安装" if row.get("detected") else "未检测到"
        extra = row.get("executable") or row.get("command") or ""
        lines.append("  %2d. %-14s %-7s %-6s %s"
                     % (index, row.get("client_id"), row.get("kind", ""),
                        mark, extra))
    return lines


def configure(home, *, enable=None, disable=None, yes=False,
              force=False, input_fn=None, output_fn=None,
              stream=None, non_interactive=False):
    """Configure enabled clients; returns the normalized config.

    ``enable``/``disable`` are comma/space-separated client ids, ``all`` or
    ``none``.  Without them, an interactive terminal prompts; a non-interactive
    call enables auto-detected clients (or none when ``yes`` is false).
    """
    home = pathlib.Path(home)
    if output_fn is None:
        def output_fn(text=""):
            print(text, file=sys.stderr)
    rows = detect.detect_all()
    ids = [row["client_id"] for row in rows]
    cfg = registry.load_config(home, missing_ok=True)
    _apply_detection(cfg)
    if enable is None and not non_interactive and sys.stdin.isatty():
        output_fn("检测到以下客户端：")
        for line in _render_rows(rows):
            output_fn(line)
        output_fn("请选择要启用的客户端（逗号分隔编号/ID，all/none，回车=全部已安装）：")
        try:
            if input_fn is not None:
                answer = input_fn("> ")
            else:
                sys.stderr.write("> ")
                sys.stderr.flush()
                answer = sys.stdin.readline().strip()
        except (EOFError, KeyboardInterrupt):
            answer = ""
        selected = _parse_selection(answer, ids) or _selected_by_detection()
    else:
        if enable:
            selected = _parse_selection(str(enable), ids)
            if str(enable).strip().lower() in ("all", "*"):
                selected = list(ids)
        elif yes:
            selected = _selected_by_detection()
        else:
            selected = []
    disabled = _parse_selection(str(disable), ids) if disable else []
    selected = [client_id for client_id in selected if client_id not in disabled]
    if not selected and not yes and enable is None and non_interactive:
        raise lib.SwarmError(
            "INPUT_SETUP_REQUIRED",
            "no clients selected; pass --enable <ids|all> or run interactively",
            lib.EXIT_USAGE)
    for client_id in ids:
        value = (cfg.get("clients") or {}).get(client_id)
        if isinstance(value, dict):
            value["enabled"] = client_id in selected
    errors = registry.validate_config(cfg)
    if errors:
        raise lib.SwarmError("INPUT_CONFIG_INVALID",
                             "generated input config is invalid: %s"
                             % "; ".join(item["message"] for item in errors[:5]),
                             lib.EXIT_USAGE, {"errors": errors})
    path = registry.save_config(home, cfg)
    _apply_detection(cfg)
    output_fn("已写入：%s" % path)
    output_fn("启用：%s" % (", ".join(selected) or "（无）"))
    output_fn("后续可直接编辑该文件新增/删除客户端；运行 "
              "`python scripts/swarm.py input validate` 校验。")
    return cfg


def status(home):
    cfg = registry.load_config(home, missing_ok=True)
    rows = []
    for client_id, value in (cfg.get("clients") or {}).items():
        row = detect.detect_client(client_id)
        row["enabled"] = bool((value or {}).get("enabled"))
        rows.append(row)
    return rows
