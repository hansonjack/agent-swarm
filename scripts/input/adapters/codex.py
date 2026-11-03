"""Codex CLI input adapter."""

from ..cli_base import CliAdapter


class Adapter(CliAdapter):
    client_id = "codex"
    display_name = "Codex"
    default_command = "codex"
