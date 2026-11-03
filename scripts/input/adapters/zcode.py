"""ZCode desktop adapter (UI Automation; selectors are config/probe driven)."""

from ..desktop_base import DesktopAdapter


class Adapter(DesktopAdapter):
    client_id = "zcode"
    display_name = "ZCode"
    default_process_names = ("ZCode.exe", "zcode.exe")
    default_title_regex = "ZCode"
