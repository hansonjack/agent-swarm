"""Adapter registry: one module per supported client."""

from .dsh import Adapter as DshAdapter
from .zcode import Adapter as ZcodeAdapter
from .workbuddy import Adapter as WorkbuddyAdapter
from .doubao import Adapter as DoubaoAdapter
from .zhipu_autoclaw import Adapter as ZhipuAutoClawAdapter
from .qianwen_office import Adapter as QianwenOfficeAdapter
from .claude_code import Adapter as ClaudeCodeAdapter
from .pi import Adapter as PiAdapter
from .opencode import Adapter as OpenCodeAdapter
from .codex import Adapter as CodexAdapter

ADAPTERS = {
    "dsh": DshAdapter,
    "zcode": ZcodeAdapter,
    "workbuddy": WorkbuddyAdapter,
    "doubao": DoubaoAdapter,
    "zhipu_autoclaw": ZhipuAutoClawAdapter,
    "qianwen_office": QianwenOfficeAdapter,
    "claude_code": ClaudeCodeAdapter,
    "pi": PiAdapter,
    "opencode": OpenCodeAdapter,
    "codex": CodexAdapter,
}


def adapter_class(name):
    return ADAPTERS.get(str(name))


def adapter_names():
    return sorted(ADAPTERS)
