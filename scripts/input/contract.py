"""Common input-layer contracts.

The adapter interface is deliberately small: the broker only needs
``capability``, ``dispatch`` and ``verify``.  Client-specific details live in
``input/adapters/<client>.py`` and selectors in the client config.
"""

from __future__ import annotations

import pathlib
from dataclasses import dataclass, field
from typing import Any


class ClientKind:
    DESKTOP = "desktop"
    CLI = "cli"
    WEB = "web"
    ALL = (DESKTOP, CLI, WEB)


class DispatchState:
    PENDING = "PENDING"
    LAUNCHING = "LAUNCHING"
    READY = "READY"
    INJECTING = "INJECTING"
    SENT = "SENT"
    JOINED = "JOINED"
    DRY_RUN = "DRY_RUN"
    BLOCKED_USER_ACTION = "BLOCKED_USER_ACTION"
    INPUT_UNCERTAIN = "INPUT_UNCERTAIN"
    FAILED = "FAILED"
    SKIP_UNSUPPORTED = "SKIP_UNSUPPORTED"
    TERMINAL = {JOINED, FAILED, SKIP_UNSUPPORTED, DRY_RUN}


@dataclass
class ClientSpec:
    """One configured client from ``input/clients.json``."""

    client_id: str
    adapter: str
    kind: str = ClientKind.DESKTOP
    display_name: str = ""
    enabled: bool = False
    launch: dict = field(default_factory=dict)
    window: dict = field(default_factory=dict)
    input: dict = field(default_factory=dict)
    verify: dict = field(default_factory=dict)
    raw: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, client_id, value):
        value = value if isinstance(value, dict) else {}
        launch = value.get("launch") if isinstance(value.get("launch"), dict) else {}
        window = value.get("window") if isinstance(value.get("window"), dict) else {}
        inp = value.get("input") if isinstance(value.get("input"), dict) else {}
        verify = value.get("verify") if isinstance(value.get("verify"), dict) else {}
        return cls(
            client_id=str(client_id),
            adapter=str(value.get("adapter") or client_id),
            kind=str(value.get("kind") or ClientKind.DESKTOP).lower(),
            display_name=str(value.get("display_name") or client_id),
            enabled=bool(value.get("enabled", False)),
            launch=dict(launch),
            window=dict(window),
            input=dict(inp),
            verify=dict(verify),
            raw=dict(value),
        )

    def to_dict(self):
        value = dict(self.raw)
        value.update({
            "adapter": self.adapter,
            "kind": self.kind,
            "display_name": self.display_name,
            "enabled": bool(self.enabled),
            "launch": dict(self.launch),
        })
        if self.window:
            value["window"] = dict(self.window)
        if self.input:
            value["input"] = dict(self.input)
        if self.verify:
            value["verify"] = dict(self.verify)
        return value


@dataclass
class LaunchContext:
    home: pathlib.Path
    launch_id: str
    launch: dict
    goal_file: pathlib.Path
    entry_prompt: str
    working_directory: pathlib.Path | None = None
    initiator: dict = field(default_factory=dict)
    dry_run: bool = False
    timeout_seconds: float = 90.0

    @property
    def launch_dir(self):
        return pathlib.Path(self.home) / "input" / "launches" / self.launch_id


@dataclass
class CapabilityReport:
    available: bool
    adapter: str
    kind: str
    reason: str = ""
    details: dict = field(default_factory=dict)

    def to_dict(self):
        return {"available": bool(self.available), "adapter": self.adapter,
                "kind": self.kind, "reason": self.reason,
                "details": dict(self.details)}


@dataclass
class DispatchResult:
    client_id: str
    state: str
    message: str = ""
    error: str = ""
    details: dict = field(default_factory=dict)

    def to_dict(self):
        return {"client_id": self.client_id, "state": self.state,
                "message": self.message, "error": self.error,
                "details": dict(self.details)}


class InputAdapter:
    """All adapters implement this small surface."""

    client_id = ""
    kind = ClientKind.DESKTOP
    display_name = ""

    def __init__(self, spec: ClientSpec, config: dict | None = None):
        self.spec = spec
        self.config = config or {}

    def capability(self) -> CapabilityReport:
        raise NotImplementedError

    def probe(self) -> dict:
        return {"client_id": self.client_id, "kind": self.kind,
                "capability": self.capability().to_dict()}

    def dispatch(self, ctx: LaunchContext) -> DispatchResult:
        raise NotImplementedError

    def verify(self, ctx: LaunchContext, timeout: float | None = None) -> str:
        raise NotImplementedError

    def close(self):
        return None
