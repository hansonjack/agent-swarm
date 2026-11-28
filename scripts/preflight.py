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
import socket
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


OPENVIKING_PORT = int(os.environ.get("OPENVIKING_PORT", "1933"))
OPENVIKING_CLI_PKG = os.environ.get("OPENVIKING_CLI_PKG", "@openviking/cli")
OPENVIKING_PLUGIN = "@openviking/dsh-memory-plugin"
OPENVIKING_DEFAULT_URL = "http://127.0.0.1:1933"


def shared_ov_conf():
    """读 ~/.openviking/ovcli.conf（url/api_key）；默认本地 dev（无 key）。"""
    conf = {}
    try:
        conf = json.loads((pathlib.Path.home() / ".openviking" / "ovcli.conf")
                          .read_text(encoding="utf-8-sig"))
    except Exception:
        conf = {}
    url = str(conf.get("url") or OPENVIKING_DEFAULT_URL).rstrip("/")
    return {"url": url, "api_key": str(conf.get("api_key") or "")}


def has_openviking_cli():
    return bool(shutil.which("ov") or shutil.which("ov.cmd") or shutil.which("ov.ps1"))


def openviking_server_up(port=None):
    """OpenViking 本地服务端口是否在监听（loopback TCP）。"""
    port = port or OPENVIKING_PORT
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1.5):
            return True
    except OSError:
        return False


def has_openviking_plugin():
    """DSH 记忆插件 @openviking/dsh-memory-plugin 是否已装进 profile。"""
    for root in _profile_roots():
        if (root / "node_modules" / "@openviking" / "dsh-memory-plugin").is_dir():
            return True
    return False


def _load_json(path):
    p = pathlib.Path(path)
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def _write_json_backup(path, data):
    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.is_file():
        shutil.copyfile(str(p), str(p) + ".bak-ov-" + str(int(time.time() * 1000)))
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _set_nested(data, keys, name, entry):
    node = data
    for k in keys:
        node = node.setdefault(k, {})
    existed = name in node
    node[name] = entry
    return existed


def configure_clients():
    """给各客户端写入本地共享 OpenViking 的 MCP 配置（合并，备份；镜像 console 的 setupClients）。"""
    conf = shared_ov_conf()
    mcp_url = conf["url"] + "/mcp"
    headers = {"Authorization": "Bearer " + conf["api_key"]} if conf["api_key"] else {}
    home = pathlib.Path.home()
    results = []

    def done(cid, action):
        results.append({"client": cid, "action": action})

    try:
        f = home / ".pi" / "agent" / "mcp.json"
        d = _load_json(f)
        ex = _set_nested(d, ["mcpServers"], "openviking",
                         {"url": mcp_url, "headers": headers, "exposure": "direct"})
        _write_json_backup(f, d)
        done("pi", "updated" if ex else "created")
    except Exception as exc:
        done("pi", "error: %r" % exc)
    try:
        f = home / ".workbuddy" / "mcp.json"
        d = _load_json(f)
        ex = _set_nested(d, ["mcpServers"], "openviking",
                         {"type": "streamableHttp", "url": mcp_url, "headers": headers, "disabled": False})
        _write_json_backup(f, d)
        done("workbuddy", "updated" if ex else "created")
    except Exception as exc:
        done("workbuddy", "error: %r" % exc)
    try:
        f = home / ".zcode" / "cli" / "config.json"
        d = _load_json(f)
        servers = d.setdefault("mcp", {}).setdefault("servers", {})
        if "openviking" not in servers:
            servers["openviking"] = {"type": "http", "url": mcp_url, "headers": headers}
            _write_json_backup(f, d)
            done("zcode", "created")
        else:
            done("zcode", "kept-existing")
    except Exception as exc:
        done("zcode", "error: %r" % exc)
    try:
        f = home / ".claude.json"
        d = _load_json(f)
        ex = _set_nested(d, ["mcpServers"], "openviking",
                         {"type": "http", "url": mcp_url, "headers": headers})
        _write_json_backup(f, d)
        done("claude_code", "updated" if ex else "created")
    except Exception as exc:
        done("claude_code", "error: %r" % exc)
    try:
        f = home / ".codex" / "config.toml"
        txt = f.read_text(encoding="utf-8") if f.is_file() else ""
        if "[mcp_servers.openviking]" in txt:
            done("codex", "kept-existing")
        else:
            if f.is_file():
                shutil.copyfile(str(f), str(f) + ".bak-ov-" + str(int(time.time() * 1000)))
            block = "\n[mcp_servers.openviking]\nurl = \"" + mcp_url + "\"\n"
            if conf["api_key"]:
                block += "\n[mcp_servers.openviking.env]\nOPENVIKING_API_KEY = \"" + conf["api_key"] + "\"\n"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(txt + block, encoding="utf-8")
            done("codex", "created")
    except Exception as exc:
        done("codex", "error: %r" % exc)
    try:
        f = home / ".qoder" / "settings.json"
        d = _load_json(f)
        servers = d.setdefault("mcpServers", {})
        if "openviking" not in servers:
            servers["openviking"] = {"type": "http", "url": mcp_url, "headers": headers}
            _write_json_backup(f, d)
            done("qoder", "created")
        else:
            done("qoder", "kept-existing")
    except Exception as exc:
        done("qoder", "error: %r" % exc)
    try:
        f = home / ".config" / "opencode" / "opencode.json"
        d = _load_json(f)
        mcp = d.setdefault("mcp", {})
        if "openviking" not in mcp:
            mcp["openviking"] = {"type": "remote", "url": mcp_url, "enabled": True}
            _write_json_backup(f, d)
            done("opencode", "created")
        else:
            done("opencode", "kept-existing")
    except Exception as exc:
        done("opencode", "error: %r" % exc)
    agy = shutil.which("agy") or shutil.which("agy.cmd")
    if agy:
        try:
            lst = subprocess.run([agy, "mcp", "list"], capture_output=True, text=True, timeout=15)
            if "openviking" in (lst.stdout or ""):
                done("agy", "kept-existing")
            else:
                r = subprocess.run([agy, "mcp", "add", "--type", "http", "openviking", mcp_url],
                                   capture_output=True, text=True, timeout=20)
                ok = r.returncode == 0 or "openviking" in (r.stdout or "")
                done("agy", "created" if ok else "error: %s" % (r.stderr or r.stdout)[:80])
        except Exception as exc:
            done("agy", "error: %r" % exc)
    else:
        done("agy", "cli-missing")
    return results


def install_openviking(profile_dir=None):
    """尽力自动安装/启动 OpenViking：CLI（npm）、服务（OPENVIKING_START_CMD）、插件（提示）。"""
    results = []
    if not has_openviking_cli():
        npm = shutil.which("npm") or shutil.which("npm.cmd")
        if npm:
            try:
                r = subprocess.run([npm, "install", "-g", OPENVIKING_CLI_PKG],
                                   capture_output=True, text=True, timeout=300)
                ok = r.returncode == 0 and has_openviking_cli()
                results.append({"component": "cli", "ok": ok,
                                "message": ("已安装 " + OPENVIKING_CLI_PKG) if ok
                                else ((r.stderr or r.stdout) or "npm install 失败")[-300:]})
            except Exception as exc:
                results.append({"component": "cli", "ok": False, "message": repr(exc)})
        else:
            results.append({"component": "cli", "ok": False, "message": "未找到 npm，无法自动安装 ov CLI"})
    if not openviking_server_up():
        start_cmd = os.environ.get("OPENVIKING_START_CMD")
        if start_cmd:
            try:
                subprocess.Popen(start_cmd, shell=True)
                time.sleep(3)
                results.append({"component": "server", "ok": openviking_server_up(),
                                "message": "已尝试启动（OPENVIKING_START_CMD）"})
            except Exception as exc:
                results.append({"component": "server", "ok": False, "message": repr(exc)})
        else:
            results.append({"component": "server", "ok": False,
                            "message": "OpenViking 服务未运行：按官方文档安装/启动 https://docs.openviking.ai ，"
                                       "或设置 OPENVIKING_START_CMD 指向启动脚本（如 start_server_task.py）。"})
    if not has_openviking_plugin():
        results.append({"component": "plugin", "ok": False,
                        "message": "DSH 记忆插件 %s 未安装：装进 DSH profile 并重启 DSH。" % OPENVIKING_PLUGIN})
    return results


def check():
    osname = detect_platform()
    platform_supported = osname in SUPPORTED_PLATFORMS
    dsh = has_dsh()
    plugin = has_console_plugin()
    ov_cli = has_openviking_cli()
    ov_server = openviking_server_up()
    ov_plugin = has_openviking_plugin()
    openviking = bool(ov_cli and ov_server and ov_plugin)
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
    if not ov_cli:
        next_steps.append("安装 OpenViking CLI：`npm install -g %s`（自检会自动尝试）。" % OPENVIKING_CLI_PKG)
    if not ov_server:
        next_steps.append(
            "OpenViking 服务未运行（127.0.0.1:%d）：按 https://docs.openviking.ai 安装/启动，"
            "或设置 OPENVIKING_START_CMD 指向启动脚本。" % OPENVIKING_PORT)
    if not ov_plugin:
        next_steps.append("DSH 记忆插件 %s 未安装：装进 DSH profile 并重启 DSH。" % OPENVIKING_PLUGIN)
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
    ok = bool(dsh and plugin and openviking and platform_supported)
    return {
        "ok": ok,
        "platform": osname,
        "platform_supported": platform_supported,
        "dsh_installed": dsh,
        "console_plugin_installed": plugin,
        "openviking_cli": ov_cli,
        "openviking_server": ov_server,
        "openviking_plugin": ov_plugin,
        "openviking_ready": openviking,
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
    lines.append("  OpenViking  : CLI %s / 服务 %s / 记忆插件 %s" % (
        mark(result.get("openviking_cli")), mark(result.get("openviking_server")),
        mark(result.get("openviking_plugin"))))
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
    messages = []
    # 1) 控制台插件：缺则从 GitHub 自动安装
    if not result["console_plugin_installed"] and not no_install:
        profile = find_profile_dir()
        if profile is None:
            messages.append("无法定位 DSH profile 目录，控制台插件自动安装未执行。")
        else:
            ok, msg = install_from_github(profile)
            messages.append(("控制台插件自动安装成功：" if ok else "控制台插件自动安装失败：") + msg)
            result = check()
            result["install_attempt"] = {"ok": ok, "message": msg}
    # 2) OpenViking：缺则尽力自动安装/启动
    if not result["openviking_ready"] and not no_install:
        ov_results = install_openviking(find_profile_dir())
        result["openviking_install_attempt"] = ov_results
        for row in ov_results:
            messages.append("OpenViking %s：%s" % (row["component"], row["message"]))
        result = check()
    # 3) 配置各客户端关于 OpenViking（就绪时）
    client_config = []
    if not no_install and has_openviking_cli() and openviking_server_up():
        client_config = configure_clients()
        result["client_config"] = client_config
    if as_json:
        print(json.dumps({"ok": result["ok"], "data": result}, ensure_ascii=False, indent=2))
    else:
        print(render(result))
        for msg in messages:
            print("  " + msg)
        if client_config:
            ok_cnt = sum(1 for c in client_config if not str(c["action"]).startswith("error"))
            print("  已配置客户端 OpenViking %d/%d：%s" % (
                ok_cnt, len(client_config),
                ", ".join("%s=%s" % (c["client"], c["action"]) for c in client_config)))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
