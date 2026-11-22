"""Client/input configuration.

Default and canonical file: ``<home>/input/clients.json`` (stdlib JSON).
For convenience an existing ``agents.yaml`` is also accepted when PyYAML is
available; setup writes JSON so a bare Python 3.9 stdlib install works.
"""

from __future__ import annotations

import copy
import json
import pathlib
import re

import swarmlib as lib

CLIENT_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
KNOWN_ADAPTERS = {
    "dsh", "zcode", "workbuddy", "doubao", "zhipu_autoclaw",
    "qianwen_office", "claude_code", "pi", "opencode", "codex", "qoder",
}

CLIENT_DEFAULTS = [
    {
        "id": "dsh", "display_name": "DSH", "kind": "desktop", "adapter": "dsh",
        "process_names": ["DeepSeek Harness.exe", "DSH.exe", "dsh.exe"],
        "title_regex": "DeepSeek Harness|DSH",
    },
    {
        "id": "zcode", "display_name": "ZCode", "kind": "desktop", "adapter": "zcode",
        "process_names": ["ZCode.exe", "zcode.exe"], "title_regex": "ZCode",
    },
    {
        "id": "workbuddy", "display_name": "WorkBuddy", "kind": "desktop",
        "adapter": "workbuddy", "process_names": ["WorkBuddy.exe", "workbuddy.exe"],
        "title_regex": "WorkBuddy",
    },
    {
        "id": "doubao", "display_name": "豆包", "kind": "desktop", "adapter": "doubao",
        "process_names": ["Doubao.exe", "doubao.exe"], "title_regex": "豆包|Doubao",
    },
    {
        "id": "zhipu_autoclaw", "display_name": "智谱 AutoClaw", "kind": "desktop",
        "adapter": "zhipu_autoclaw",
        "process_names": ["AutoClaw2.exe", "AutoClaw.exe"],
        "title_regex": "AutoClaw|智谱",
    },
    {
        "id": "qianwen_office", "display_name": "千问办公", "kind": "desktop",
        "adapter": "qianwen_office",
        "process_names": ["QianwenOffice.exe", "Qianwen.exe"],
        "title_regex": "千问|Qianwen",
    },
    {
        "id": "claude_code", "display_name": "Claude Code", "kind": "cli",
        "adapter": "claude_code", "commands": ["claude"],
    },
    {
        "id": "pi", "display_name": "Pi", "kind": "cli", "adapter": "pi",
        "commands": ["pi"],
    },
    {
        "id": "opencode", "display_name": "OpenCode", "kind": "cli",
        "adapter": "opencode", "commands": ["opencode"],
    },
    {
        "id": "codex", "display_name": "Codex", "kind": "cli", "adapter": "codex",
        "commands": ["codex"],
    },
    {
        "id": "qoder", "display_name": "Qoder", "kind": "cli", "adapter": "qoder",
        "commands": ["qodercli"],
    },
]

INPUT_DEFAULTS = {
    "desktop_serial": True,
    "injection_timeout_seconds": 30,
    "verify_timeout_seconds": 90,
    "clipboard_restore": True,
    "prompt_mode": "join",
    "launch_missing": False,
    "allow_unsafe_insert": False,
    "allow_heuristic_input": False,
}


def input_dir(home) -> pathlib.Path:
    return pathlib.Path(home) / "input"


def config_path(home, prefer_yaml: bool = False) -> pathlib.Path:
    base = input_dir(home)
    yaml_path = base / "agents.yaml"
    json_path = base / "clients.json"
    if prefer_yaml and yaml_path.is_file():
        return yaml_path
    if yaml_path.is_file():
        return yaml_path
    return json_path


def _load_yaml(path: pathlib.Path):
    try:
        import yaml  # type: ignore
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise lib.SwarmError(
            "INPUT_CONFIG_INVALID",
            "%s exists but PyYAML is not installed; use clients.json or "
            "install PyYAML" % path,
            lib.EXIT_USAGE, {"path": str(path)}) from exc
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _default_client(spec: dict) -> dict:
    value = {
        "enabled": False,
        "adapter": spec["adapter"],
        "kind": spec["kind"],
        "display_name": spec["display_name"],
        "launch": {"executable": "", "arguments": []},
        "input": {"method": "uia", "prompt_mode": "join"},
        "verify": {"timeout_seconds": 90},
    }
    if spec["kind"] == "desktop":
        value["window"] = {"process_names": list(spec.get("process_names") or []),
                           "title_regex": spec.get("title_regex") or ""}
    else:
        value["launch"] = {"command": (spec.get("commands") or [""])[0],
                           "arguments": [], "stdin": True, "mode": "background"}
    return value


def default_config() -> dict:
    return {
        "version": 1,
        "input": dict(INPUT_DEFAULTS),
        "clients": {spec["id"]: _default_client(spec) for spec in CLIENT_DEFAULTS},
    }


def normalize_config(raw: dict) -> dict:
    cfg = default_config()
    raw = raw if isinstance(raw, dict) else {}
    if isinstance(raw.get("input"), dict):
        cfg["input"].update(raw["input"])
    clients = raw.get("clients")
    if isinstance(clients, dict):
        # A config with an explicit clients map is authoritative: clients the
        # user deleted must stay deleted.  Known clients are merged with their
        # defaults; custom/unknown entries are preserved for validation.
        known_defaults = dict(cfg["clients"])
        cfg["clients"] = {}
        for client_id, value in clients.items():
            if not CLIENT_ID_RE.match(str(client_id)):
                continue
            merged = copy.deepcopy(known_defaults.get(str(client_id)) or {})
            if not merged:
                merged = {"enabled": False, "adapter": str(client_id),
                          "kind": "desktop", "display_name": str(client_id),
                          "launch": {}, "input": {}, "verify": {}}
            if isinstance(value, dict):
                merged.update(value)
                if isinstance(value.get("launch"), dict):
                    merged["launch"] = dict(value["launch"])
                if isinstance(value.get("window"), dict):
                    merged["window"] = dict(value["window"])
                if isinstance(value.get("input"), dict):
                    merged["input"] = dict(value["input"])
                if isinstance(value.get("verify"), dict):
                    merged["verify"] = dict(value["verify"])
            cfg["clients"][str(client_id)] = merged
    cfg["version"] = int(raw.get("version") or 1)
    return cfg


def load_config(home, *, missing_ok: bool = True) -> dict:
    path = config_path(home)
    if not path.is_file():
        if missing_ok:
            return default_config()
        raise lib.SwarmError("INPUT_CONFIG_MISSING",
                             "input config not found: %s" % path,
                             lib.EXIT_NOT_FOUND, {"path": str(path)})
    if path.suffix.lower() in (".yaml", ".yml"):
        raw = _load_yaml(path)
    else:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise lib.SwarmError("INPUT_CONFIG_INVALID",
                                 "cannot parse %s: %s" % (path, exc),
                                 lib.EXIT_USAGE, {"path": str(path)}) from exc
    return normalize_config(raw)


def save_config(home, cfg: dict, *, path=None) -> pathlib.Path:
    cfg = normalize_config(cfg)
    path = pathlib.Path(path) if path else config_path(home)
    if not path.is_file():
        path = input_dir(home) / "clients.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix.lower() in (".yaml", ".yml"):
        try:
            import yaml  # type: ignore
        except ImportError as exc:  # pragma: no cover - environment dependent
            raise lib.SwarmError(
                "INPUT_CONFIG_INVALID",
                "cannot update %s without PyYAML; use clients.json" % path,
                lib.EXIT_USAGE) from exc
        path.write_text(yaml.safe_dump(cfg, allow_unicode=True,
                                       sort_keys=False), encoding="utf-8")
    else:
        lib.write_json(path, cfg)
    return path


def config_exists(home) -> bool:
    base = input_dir(home)
    return (base / "clients.json").is_file() or (base / "agents.yaml").is_file()


def validate_config(cfg: dict) -> list[dict]:
    errors = []
    cfg = cfg if isinstance(cfg, dict) else {}
    if cfg.get("version") != 1:
        errors.append({"where": "version", "message": "version must be 1"})
    clients = cfg.get("clients")
    if not isinstance(clients, dict):
        errors.append({"where": "clients", "message": "clients must be an object"})
        return errors
    for client_id, value in clients.items():
        where = "clients.%s" % client_id
        if not CLIENT_ID_RE.match(str(client_id)):
            errors.append({"where": where, "message": "invalid client id"})
        if not isinstance(value, dict):
            errors.append({"where": where, "message": "client must be an object"})
            continue
        kind = str(value.get("kind") or "")
        if kind not in ("desktop", "cli", "web"):
            errors.append({"where": where + ".kind",
                           "message": "kind must be desktop|cli|web"})
        adapter = str(value.get("adapter") or "")
        if not adapter:
            errors.append({"where": where + ".adapter", "message": "adapter required"})
        elif adapter not in KNOWN_ADAPTERS:
            errors.append({"where": where + ".adapter",
                           "message": "unknown adapter %r" % adapter})
        if not isinstance(value.get("enabled", False), bool):
            errors.append({"where": where + ".enabled", "message": "must be bool"})
        launch = value.get("launch")
        if launch is not None and not isinstance(launch, dict):
            errors.append({"where": where + ".launch", "message": "must be object"})
    return errors


def enabled_specs(cfg: dict):
    from .contract import ClientSpec
    clients = cfg.get("clients") if isinstance(cfg, dict) else {}
    if not isinstance(clients, dict):
        return []
    out = []
    for client_id, value in clients.items():
        spec = ClientSpec.from_dict(client_id, value)
        if spec.enabled:
            out.append(spec)
    return out


def client_spec(cfg: dict, client_id: str):
    from .contract import ClientSpec
    value = (cfg.get("clients") or {}).get(client_id)
    if not isinstance(value, dict):
        return None
    return ClientSpec.from_dict(client_id, value)
