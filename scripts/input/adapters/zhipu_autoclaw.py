"""智谱 AutoClaw desktop adapter (UI Automation)."""

from ..desktop_base import DesktopAdapter


class Adapter(DesktopAdapter):
    client_id = "zhipu_autoclaw"
    display_name = "智谱 AutoClaw"
    default_process_names = ("AutoClaw.exe", "zhipu.exe")
    default_title_regex = "AutoClaw|智谱"
