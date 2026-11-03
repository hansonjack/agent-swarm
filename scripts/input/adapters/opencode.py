"""OpenCode CLI input adapter."""

from ..cli_base import CliAdapter


class Adapter(CliAdapter):
    client_id = "opencode"
    display_name = "OpenCode"
    default_command = "opencode"
    default_arguments = ("run", "--auto", "{entry}")
