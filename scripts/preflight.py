#!/usr/bin/env python3
"""使用前环境自检：DeepSeek Harness（DSH）+ 本技能控制台插件 + 平台适配。

新用户装了本技能后，先跑这个：
    python scripts/preflight.py            # 人读
    python scripts/preflight.py --json     # 机器读

检查项：
1. DSH 是否安装（dsh 命令 / DSH_HOME / ~/.dsh 目录）。
2. 本技能的控制台插件 agent-swarm-console 是否安装（DSH profile 的 node_modules）。
3. 平台是否适配：本技能目前**只适配 Windows**；macOS / Linux / iOS 需要自行调整。

输出 ok=false 时，next_steps 给出安装/调整指引。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import pathlib
import platform
import shutil
import subprocess
import sys
import tempfile
import time

PLUGIN_NAME = "agent-swarm-console"
REPO_URL = os.environ.get("AGENT_SWARM_REPO_URL", "https://github.com/hansonjack/agent-swarm.git")
SUPPORTED_PLATFORMS = ("windows",)


def detect_platform():
    """返回 'windows' | 'darwin' | 'linux' | 'ios' | 'unknown'。"""
    try:
        sysname = platform.system().lower()
    except Exception:
        sysname = ""
    if sysname.startswith("win"):
        return "windows"
    if sysname == "darwin":
        # 桌面 macOS；真机 iOS 不会跑到这里，但用户若在 iOS 环境会命中下面兜底。
        return "darwin"
    if sysname == "linux":
        # Android/其它 Linux 派生的移动端也归 linux，交由提示文案说明。
        return "linux"
    if sysname in ("ios", "iphone", "ipad"):
        return "ios"
    return sysname or "unknown"


def has_dsh():
    """DSH 是否安装：环境变量 DSH_HOME、dsh 命令、或 ~/.dsh 目录。"""
    home_env = os.environ.get("DSH_HOME")
    if home_env and pathlib.Path(home_env).is_dir():
        return True
    if shutil.which("dsh") or shutil.which("dsh.cmd") or shutil.which("dsh.exe"):
        return True
    return (pathlib.Path.home() / ".dsh").is_dir()


def _profile_roots():
    roots = []
    env = os.environ.get("DSH_PROFILE_DIR")
    if env:
        roots.append(pathlib.Path(env))
    home_env = os.environ.get("DSH_HOME")
    base = pathlib.Path(home_env) if home_env else (pathlib.Path.home() / ".dsh")
    roots.append(base / "profiles")
    return roots


def has_console_plugin():
    """本技能控制台插件是否已安装（DSH profile 的 node_modules 下）。"""
    for root in _profile_roots():
        direct = root / "node_modules" / PLUGIN_NAME
        if direct.is_dir():
            return True
        for cand in glob.glob(str(root / "*" / "node_modules" / PLUGIN_NAME)):
            if pathlib.Path(cand).is_dir():
                return True
    # 兜底：在 ~/.dsh 下任意探测一次
    base = os.environ.get("DSH_HOME") or str(pathlib.Path.home() / ".dsh")
    for cand in glob.glob(os.path.join(base, "**", PLUGIN_NAME), recursive=True):
        if pathlib.Path(cand).is_dir():
            return True
    return False


ADVISORY = (
    "agent-swarm 最好配合 DeepSeek Harness（DSH）+ 控制台插件 agent-swarm-console 使用："
    "一次输入自动分发到所有客户端、面板查看任务/审批、自动派发与自愈，都由该插件提供；"
    "只装技能不装插件时，仍可用纯 CLI 手动跑脚本，但没有分发与面板体验。"
)


def check():
    osname = detect_platform()
    platform_supported = osname in SUPPORTED_PLATFORMS
    dsh = has_dsh()
    plugin = has_console_plugin()
    next_steps = []
    if not dsh:
        next_steps.append(
            "安装 DeepSeek Harness（DSH）：本技能需配合 DSH 使用。按官方文档安装，安装后确认 "
            "`dsh` 命令可用或 `~/.dsh` 目录存在（Windows 安装包/Docker 均可）。"
        )
    if not plugin:
        next_steps.append(
            "安装本技能对应的控制台插件 `agent-swarm-console`：本技能需配合该 DSH 插件才能"
            "自动分发/看板/审批。装进 DSH profile 的 node_modules（插件市场 / npm 包 / 本仓库"
            " console-plugin 目录），安装后重启 DSH。"
        )
    if not platform_supported:
        label = {
            "darwin": "macOS",
            "linux": "Linux/Android",
            "ios": "iOS",
        }.get(osname, osname)
        next_steps.append(
            "注意：本技能目前**只适配 Windows**，检测到 %s。多数脚本可能仍能跑，但"
            "路径分隔符、PowerShell 原生对话框、clients 启动命令等需要自行调整（iOS 尤其"
            "不适合本技能：需要桌面端 Python/Node/clients 环境）。" % label
        )
    ok = bool(dsh and plugin and platform_supported)
    return {
        "ok": ok,
        "platform": osname,
        "platform_supported": platform_supported,
        "dsh_installed": dsh,
        "console_plugin_installed": plugin,
        "advisory": ADVISORY,
        "next_steps": next_steps,
    }


def render(result):
    lines = []
    mark = lambda b: "[OK]" if b else "[!!]"
    lines.append("agent-swarm 环境自检（安装后立即确认）")
    lines.append("  平台        : %s（%s）" % (
        result["platform"],
        "已适配" if result["platform_supported"] else "未适配，需自行调整"))
    lines.append("  DSH         : %s %s" % (mark(result["dsh_installed"]), "已安装" if result["dsh_installed"] else "未检测到"))
    lines.append("  控制台插件  : %s %s" % (
        mark(result["console_plugin_installed"]),
        "已安装" if result["console_plugin_installed"] else "未检测到"))
    lines.append("  总状态      : %s" % ("OK" if result["ok"] else "需处理"))
    lines.append("  说明        : " + result["advisory"])
    if result["next_steps"]:
        lines.append("  下一步：")
        for step in result["next_steps"]:
            lines.append("    - " + step)
    return "\n".join(lines)


def find_profile_dir():
    """定位 DSH profile：DSH_PROFILE_DIR > ~/.dsh/profiles/desktop > 唯一 profile。"""
    env = os.environ.get("DSH_PROFILE_DIR")
    if env and pathlib.Path(env).is_dir():
        return pathlib.Path(env)
    base = pathlib.Path(os.environ.get("DSH_HOME") or (pathlib.Path.home() / ".dsh")) / "profiles"
    desktop = base / "desktop"
    if desktop.is_dir():
        return desktop
    if base.is_dir():
        subs = [p for p in base.iterdir()
                if p.is_dir() and (p / "package.json").is_file()]
        if len(subs) == 1:
            return subs[0]
    return None


def _git_clone(repo_url, dest):
    """git clone --depth 1；Windows 用 openssl 后端绕开 schannel 吊销检查。"""
    attempts = []
    is_win = platform.system().lower().startswith("win")
    pref = ["-c", "http.sslBackend=openssl", "-c", "http.schannelCheckRevoke=false"] if is_win else []
    attempts.append(["git", *pref, "clone", "--depth", "1", repo_url, dest])
    attempts.append(["git", "clone", "--depth", "1", repo_url, dest])
    last = ""
    for cmd in attempts:
        if pathlib.Path(dest).exists():
            shutil.rmtree(str(dest), ignore_errors=True)
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
            if r.returncode == 0 and pathlib.Path(dest).is_dir():
                return True, ""
            last = (r.stderr or r.stdout or "").strip()[-400:]
        except Exception as exc:
            last = repr(exc)
    return False, last or "git clone failed"


def merge_bundle_into_profile(profile_dir, plugin_name=PLUGIN_NAME):
    """把插件加入 profile package.json 的 dsh.profile.bundles（幂等，自动备份）。"""
    pkg_path = pathlib.Path(profile_dir) / "package.json"
    if not pkg_path.is_file():
        return False, "profile package.json 不存在: %s" % pkg_path
    try:
        data = json.loads(pkg_path.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        return False, "package.json 解析失败: %r" % exc
    bundles = data.setdefault("dsh", {}).setdefault("profile", {}).setdefault("bundles", [])
    if plugin_name in bundles:
        return False, "bundles 已含 %s（无需改动）" % plugin_name
    bundles.append(plugin_name)
    backup = pkg_path.with_name("package.json.bak-preflight-%s" % time.strftime("%Y%m%d-%H%M%S"))
    shutil.copyfile(str(pkg_path), str(backup))
    pkg_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return True, "已加入 bundles（备份 %s）" % backup.name


def install_from_github(profile_dir, repo_url=REPO_URL):
    """从 GitHub 拉取 console-plugin 并装进 profile node_modules（免 pnpm）。"""
    profile_dir = pathlib.Path(profile_dir)
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="agent-swarm-preflight-"))
    try:
        repo_dst = tmp / "repo"
        ok, err = _git_clone(repo_url, str(repo_dst))
        if not ok:
            return False, "从 GitHub 下载失败（网络/代理/缺 git）: %s" % err
        src = repo_dst / "console-plugin"
        if not (src / "package.json").is_file():
            return False, "下载内容里没有 console-plugin/package.json"
        target = profile_dir / "node_modules" / PLUGIN_NAME
        if target.exists():
            backup = target.with_name("%s.bak-preflight-%s"
                                      % (PLUGIN_NAME, time.strftime("%Y%m%d-%H%M%S")))
            try:
                shutil.move(str(target), str(backup))
            except Exception:
                shutil.rmtree(str(target), ignore_errors=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(str(src), str(target))
        changed, info = merge_bundle_into_profile(profile_dir)
        registered = changed or ("已含" in info)
        msg = "已安装到 %s；bundles %s" % (target, "已更新" if changed else info)
        if not registered:
            return False, msg + "（插件已复制但注册失败，请手动把 agent-swarm-console 加进 profile 的 dsh.profile.bundles）"
        return True, msg + "；重启 DSH 生效"
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)


def build_parser():
    parser = argparse.ArgumentParser(
        prog="preflight.py",
        description="使用前环境自检：DSH + 控制台插件 + 平台适配（缺插件自动从 GitHub 安装）")
    parser.add_argument("--json", action="store_true", help="机器可读 JSON 输出")
    parser.add_argument("--no-install", action="store_true",
                        help="只检测，不自动安装缺失的控制台插件")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    as_json = args.json
    no_install = args.no_install
    result = check()
    install_message = ""
    if not result["console_plugin_installed"] and not no_install:
        profile = find_profile_dir()
        if profile is None:
            install_message = ("无法定位 DSH profile 目录，自动安装未执行；请按 next_steps 手动安装。")
        else:
            ok, msg = install_from_github(profile)
            install_message = ("控制台插件自动安装成功：" if ok else "控制台插件自动安装失败：") + msg
            result = check()
            result["install_attempt"] = {"ok": ok, "message": msg}
    if as_json:
        print(json.dumps({"ok": result["ok"], "data": result}, ensure_ascii=False, indent=2))
    else:
        print(render(result))
        if install_message:
            print("  " + install_message)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
