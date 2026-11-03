"""千问办公 desktop adapter (UI Automation)."""

from ..desktop_base import DesktopAdapter


class Adapter(DesktopAdapter):
    client_id = "qianwen_office"
    display_name = "千问办公"
    default_process_names = ("QianwenOffice.exe", "Qianwen.exe", "qianwen.exe")
    default_title_regex = "千问|Qianwen"
