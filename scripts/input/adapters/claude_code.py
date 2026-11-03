"""Claude Code CLI input adapter."""

from ..cli_base import CliAdapter


class Adapter(CliAdapter):
    client_id = "claude_code"
    display_name = "Claude Code"
    default_command = "claude"
