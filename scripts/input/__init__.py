"""Input automation subsystem for agent-swarm.

Structure:

    input/
      contract.py       common data structures and adapter interfaces
      registry.py       ~/.agent-swarm/input/clients.json (clients/adapters)
      launch_store.py   launch.json / goal.txt / dispatch.jsonl / ack files
      detect.py         installed-client probing used by the setup wizard
      setup.py          post-install interactive/non-interactive configuration
      windows_uia.py    optional Windows UI Automation backend
      desktop_base.py   shared desktop adapter flow
      cli_base.py       shared CLI adapter flow
      broker.py         dispatch + verify orchestration
      adapters/         one module per supported client
      diagnostics.py    UIA tree/probe diagnostics

The core swarm (claim/election/etc.) does not import this package; it is an
optional input layer.  Live desktop injection needs a Windows UIA backend
(``uiautomation`` or ``pywinauto``); without it desktop adapters report a
clear INPUT_DEPENDENCY_MISSING and the rest of swarm keeps working.
"""

from .contract import (  # noqa: F401
    ClientKind,
    DispatchState,
    LaunchContext,
    InputAdapter,
)

__all__ = [
    "ClientKind", "DispatchState", "LaunchContext", "InputAdapter",
]
