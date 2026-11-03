"""Pi CLI input adapter."""

from ..cli_base import CliAdapter


class Adapter(CliAdapter):
    client_id = "pi"
    display_name = "Pi"
    default_command = "pi"
    default_arguments = ("-p", "{entry}", "--approve")
