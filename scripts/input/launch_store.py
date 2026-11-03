"""Launch descriptors and per-client dispatch/ack state."""

from __future__ import annotations

import hashlib
import json
import pathlib
import secrets
import time

import swarmlib as lib
from .contract import LaunchContext

LAUNCH_ID_RE = None  # validated by prefix below


def _now():
    return lib.ts_str()


def launches_dir(home) -> pathlib.Path:
    return pathlib.Path(home) / "input" / "launches"


def launch_dir(home, launch_id: str) -> pathlib.Path:
    if not launch_id or any(ch not in "L-0123456789abcdefABCDEF" for ch in launch_id):
        raise lib.SwarmError("INPUT_LAUNCH_INVALID",
                             "invalid launch id %r" % launch_id,
                             lib.EXIT_USAGE, {"launch_id": launch_id})
    return launches_dir(home) / launch_id


def new_launch_id() -> str:
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    return "L-%s-%s" % (stamp, secrets.token_hex(3))


def create_launch(home, goal_file, initiator: dict,
                  project_id: str | None = None,
                  targets: list[str] | None = None,
                  entry_prompt: str | None = None,
                  working_directory: str | None = None) -> dict:
    goal_path = pathlib.Path(goal_file)
    if not goal_path.is_file():
        raise lib.SwarmError("USAGE", "goal file not found: %s" % goal_path,
                             lib.EXIT_USAGE, {"goal_file": str(goal_path)})
    text = goal_path.read_text(encoding="utf-8")
    if not text.strip():
        raise lib.SwarmError("USAGE", "goal file is empty: %s" % goal_path,
                             lib.EXIT_USAGE, {"goal_file": str(goal_path)})
    workdir = pathlib.Path(working_directory or pathlib.Path.cwd())
    try:
        workdir = workdir.expanduser().resolve()
    except OSError:
        workdir = pathlib.Path.cwd()
    if not workdir.is_dir():
        raise lib.SwarmError("USAGE",
                             "working directory does not exist: %s" % workdir,
                             lib.EXIT_USAGE, {"working_directory": str(workdir)})
    launch_id = new_launch_id()
    directory = launch_dir(home, launch_id)
    directory.mkdir(parents=True, exist_ok=False)
    (directory / "goal.txt").write_text(text, encoding="utf-8")
    # The auto-input must carry the user's original goal text, not a synthetic
    # join token: clients should see the same instruction the user typed, and
    # entering with the same goal deterministically joins the same project.
    prompt = entry_prompt or ("/agent-swarm " + " ".join(text.split()))
    prompt = (prompt.replace("{launch_id}", launch_id)
              .replace("{goal_file}", str(directory / "goal.txt"))
              .replace("{working_directory}", str(workdir))
              .replace("${PROJECT_ROOT}", str(workdir)))
    (directory / "entry.txt").write_text(prompt + "\n", encoding="utf-8")
    launch = {
        "launch_id": launch_id,
        "goal_file": str(directory / "goal.txt"),
        "goal_sha256": "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "goal_key": lib.goal_key(text),
        "working_directory": str(workdir),
        "project_id": project_id,
        "initiator": dict(initiator or {}),
        "targets": list(targets or []),
        "entry_prompt": prompt,
        "status": "CREATED",
        "created_at": _now(),
        "updated_at": _now(),
        "version": 1,
    }
    lib.write_json(directory / "launch.json", launch)
    return launch


def load_launch(home, launch_id: str) -> dict:
    path = launch_dir(home, launch_id) / "launch.json"
    if not path.is_file():
        raise lib.SwarmError("INPUT_LAUNCH_NOT_FOUND",
                             "launch not found: %s" % launch_id,
                             lib.EXIT_NOT_FOUND, {"launch_id": launch_id})
    doc = lib.read_json(path)
    if not isinstance(doc, dict):
        raise lib.SwarmError("INPUT_LAUNCH_INVALID",
                             "launch.json is not an object",
                             lib.EXIT_USAGE, {"launch_id": launch_id})
    return doc


def list_launches(home):
    base = launches_dir(home)
    if not base.is_dir():
        return []
    out = []
    for child in sorted(base.iterdir(), reverse=True):
        path = child / "launch.json"
        if not child.is_dir() or not path.is_file():
            continue
        try:
            doc = lib.read_json(path)
        except (OSError, ValueError, lib.SwarmError):
            continue
        if isinstance(doc, dict):
            out.append(doc)
    return out


def context(home, launch: dict, *, dry_run=False) -> LaunchContext:
    goal = pathlib.Path(launch.get("goal_file") or "")
    workdir = launch.get("working_directory")
    return LaunchContext(
        home=pathlib.Path(home),
        launch_id=str(launch.get("launch_id") or ""),
        launch=launch,
        goal_file=goal,
        entry_prompt=str(launch.get("entry_prompt") or ""),
        working_directory=pathlib.Path(workdir) if workdir else None,
        initiator=dict(launch.get("initiator") or {}),
        dry_run=bool(dry_run),
    )


def dispatch_path(home, launch_id: str) -> pathlib.Path:
    return launch_dir(home, launch_id) / "dispatch.jsonl"


def append_dispatch(home, launch_id: str, row: dict) -> dict:
    row = dict(row)
    row.setdefault("ts", _now())
    path = dispatch_path(home, launch_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    return row


def read_dispatch(home, launch_id: str, client_id: str | None = None):
    path = dispatch_path(home, launch_id)
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if client_id is None or row.get("client_id") == client_id:
            rows.append(row)
    return rows


def latest_state(home, launch_id: str, client_id: str) -> str | None:
    rows = read_dispatch(home, launch_id, client_id)
    return rows[-1].get("state") if rows else None


def update_status(home, launch_id: str, status: str, **extra) -> dict:
    launch = load_launch(home, launch_id)
    launch["status"] = status
    launch["updated_at"] = _now()
    for key, value in extra.items():
        launch[key] = value
    launch["version"] = int(launch.get("version") or 1) + 1
    lib.write_json(launch_dir(home, launch_id) / "launch.json", launch)
    return launch


def ack_path(home, launch_id: str, client_id: str, agent_id: str | None = None):
    directory = launch_dir(home, launch_id) / "acks"
    safe_agent = (agent_id or "*").replace("/", "_").replace("\\", "_")
    return directory / ("%s__%s.json" % (client_id, safe_agent))


def write_ack(home, launch_id: str, client_id: str, agent_id: str,
              project_id: str | None = None, extra: dict | None = None) -> dict:
    row = {
        "launch_id": launch_id,
        "client_id": client_id,
        "agent_id": agent_id,
        "project_id": project_id,
        "joined_at": _now(),
    }
    if extra:
        row.update(extra)
    path = ack_path(home, launch_id, client_id, agent_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    lib.write_json(path, row)
    append_dispatch(home, launch_id, {
        "client_id": client_id, "state": "JOINED", "agent_id": agent_id,
        "project_id": project_id, "ack": str(path),
    })
    return row


def find_acks(home, launch_id: str, client_id: str | None = None):
    base = launch_dir(home, launch_id) / "acks"
    if not base.is_dir():
        return []
    out = []
    for path in sorted(base.glob("*.json")):
        try:
            doc = lib.read_json(path)
        except (OSError, ValueError, lib.SwarmError):
            continue
        if not isinstance(doc, dict):
            continue
        if client_id is not None and doc.get("client_id") != client_id:
            continue
        out.append(doc)
    return out


def wait_ack(home, launch_id: str, client_id: str, timeout: float = 0.0,
             interval: float = 0.5) -> dict | None:
    deadline = time.monotonic() + max(0.0, float(timeout or 0))
    while True:
        acks = find_acks(home, launch_id, client_id)
        if acks:
            return acks[-1]
        if time.monotonic() >= deadline:
            return None
        time.sleep(interval)


def set_targets(home, launch_id: str, targets: list[str]) -> dict:
    launch = load_launch(home, launch_id)
    launch["targets"] = list(targets)
    launch["updated_at"] = _now()
    launch["version"] = int(launch.get("version") or 1) + 1
    lib.write_json(launch_dir(home, launch_id) / "launch.json", launch)
    return launch
