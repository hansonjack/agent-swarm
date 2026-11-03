"""WorkBuddy desktop adapter (UI Automation; selectors are config/probe driven)."""

from ..desktop_base import DesktopAdapter


class Adapter(DesktopAdapter):
    client_id = "workbuddy"
    display_name = "WorkBuddy"
    default_process_names = ("WorkBuddy.exe", "workbuddy.exe")
    default_title_regex = "WorkBuddy"
