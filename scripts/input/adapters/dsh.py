"""DSH desktop adapter (UI Automation; selectors are config/probe driven)."""

from ..desktop_base import DesktopAdapter


class Adapter(DesktopAdapter):
    client_id = "dsh"
    display_name = "DSH"
    default_process_names = ("DSH.exe", "dsh.exe")
    default_title_regex = "DSH"
