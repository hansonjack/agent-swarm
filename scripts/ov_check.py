#!/usr/bin/env python3
"""ov_check.py — 可选诊断：检查共享 OpenViking 连通性/认证/共享命名空间。

只读：不发写请求，不参与任务板/认领，纯标准库（urllib）。
读取 ~/.openviking/ovcli.conf 的 url/api_key；可用 --url/--key 覆盖。

用法:
    python scripts/ov_check.py --json
    python scripts/ov_check.py --url http://192.168.6.11:1933 --json
    python scripts/ov_check.py --uri viking://resources/agent-swarm/_ov-check --json

退出码: 0 通过；2 连接/认证/服务失败；4 本地配置缺失。
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys
import urllib.error
import urllib.parse
import urllib.request


def load_cli_conf() -> dict:
    path = pathlib.Path.home() / ".openviking" / "ovcli.conf"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def http_json(url: str, key: str, timeout: float) -> tuple[int, dict]:
    headers = {
        "Accept": "application/json",
        "User-Agent": "agent-swarm-ov-check/1.0",
    }
    # dev 模式（本地 OV，auth_mode=dev）无需 key；只有拿到 key 才带 Authorization。
    if key:
        headers["Authorization"] = "Bearer %s" % key
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            try:
                body = json.loads(raw)
            except ValueError:
                body = {"raw": raw[:500]}
            return resp.status, body if isinstance(body, dict) else {"result": body}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            body = json.loads(raw)
        except ValueError:
            body = {"raw": raw[:500]}
        return exc.code, body if isinstance(body, dict) else {"result": body}
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return 0, {"error": "%s: %s" % (type(exc).__name__, exc)}


def main(argv: list[str] | None = None) -> int:
    conf = load_cli_conf()
    parser = argparse.ArgumentParser(description="Check shared OpenViking connectivity (read-only)")
    parser.add_argument("--url", default=conf.get("url") or "")
    parser.add_argument("--key", default=conf.get("api_key") or "")
    parser.add_argument("--uri", default="viking://resources/agent-swarm",
                        help="shared namespace to list (default: swarm root)")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--timeout", type=float, default=15.0)
    args = parser.parse_args(argv)

    base = (args.url or "").rstrip("/")
    key = args.key or ""
    out = {
        "ok": False,
        "url": base,
        "auth": False,
        "user": None,
        "version": None,
        "shared_root": args.uri,
        "entries": [],
        "error": None,
    }

    if not base:
        out["error"] = "missing url (check ~/.openviking/ovcli.conf or --url); dev 模式无需 key"
        if args.json:
            print(json.dumps(out, ensure_ascii=False))
        else:
            print("FAIL: %s" % out["error"])
        return 4

    status_code, status = http_json(base + "/api/v1/system/status", key, args.timeout)
    result = status.get("result") if isinstance(status.get("result"), dict) else {}
    if status_code == 200 and status.get("ok", True) is not False:
        out["auth"] = True
        out["version"] = result.get("version") or status.get("version")
        out["user"] = result.get("user")
    else:
        out["error"] = "status endpoint failed: HTTP %s %s" % (
            status_code, (status.get("error") or status.get("message") or status))
        if args.json:
            print(json.dumps(out, ensure_ascii=False))
        else:
            print("FAIL: %s" % out["error"])
        return 2

    query = urllib.parse.urlencode({"uri": args.uri, "output": "original"})
    ls_code, ls = http_json(base + "/api/v1/fs/ls?" + query, key, args.timeout)
    entries = ls.get("result") if isinstance(ls.get("result"), list) else []
    out["shared_root_exists"] = bool(entries) or ls_code == 200
    out["entries"] = [
        {"name": e.get("name"), "is_dir": bool(e.get("isDir"))}
        for e in entries[:20] if isinstance(e, dict)
    ]
    out["ok"] = out["auth"]

    if args.json:
        print(json.dumps(out, ensure_ascii=False))
    else:
        print("URL       : %s" % out["url"])
        print("Auth      : %s" % ("ok" if out["auth"] else "FAILED"))
        print("User      : %s" % (out["user"] or "-"))
        print("Version   : %s" % (out["version"] or "-"))
        print("Shared root: %s (%s entries)" % (out["shared_root"], len(out["entries"])))
        for e in out["entries"]:
            print("  %s %s" % ("[dir]" if e["is_dir"] else "[file]", e["name"]))
        if not entries:
            print("  (empty or not created yet)")
    return 0 if out["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
