"""豆包 desktop adapter (UI Automation; selectors are config/probe driven)."""

from ..desktop_base import DesktopAdapter


class Adapter(DesktopAdapter):
    client_id = "doubao"
    display_name = "豆包"
    default_process_names = ("Doubao.exe", "doubao.exe")
    default_title_regex = "豆包|Doubao"
