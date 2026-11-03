"""Claude Code CLI input adapter."""

from ..cli_base import CliAdapter


class Adapter(CliAdapter):
    client_id = "claude_code"
    display_name = "Claude Code"
    default_command = "claude"
    # -p: non-interactive prompt; allow only the local python entry command
    # needed for the join handshake. Users can replace arguments in config.
    default_arguments = ("-p", "{entry}", "--allowedTools", "Bash(python:*)")
