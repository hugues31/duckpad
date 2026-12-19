"""What `duckpad run`, `duckpad mcp` and `duckpad validate` share: the server address, the API token,
usage errors and exit codes.

The module uses only the standard library: `duckpad run` imports it without DuckDB or the server.
"""

import argparse
import os
import re
import sys
import urllib.parse
from pathlib import Path

LOCAL_SERVER = "http://127.0.0.1:8765"
LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")
# One table for every client command; each uses the codes that apply to it (docs/AUTOMATION.md).
SUCCESS, FAILED, PARTIAL_FAILURE, CANCELED, BUSY, REFUSED, TIMEOUT, UNREACHABLE = range(8)
RUN_EXIT_CODES = (
    "Exit codes: 0 success, 1 failed, 2 partial failure, 3 canceled or interrupted, 4 already running, "
    "5 refused or invalid usage, 6 timeout, 7 server unreachable."
)
VALIDATE_EXIT_CODES = (
    "Exit codes: 0 valid, 1 invalid definitions, 5 refused or invalid usage, 7 server unreachable."
)
MCP_EXIT_CODES = "Exit codes: 0 the MCP client closed the connection, 5 invalid usage."
# The API tokens that people and service accounts create. Tokens that apps receive through OAuth
# (`dpo_`) only open the agent API from the app they were issued to.
API_TOKEN = re.compile(r"dpk_[A-Za-z0-9_-]+")


class Parser(argparse.ArgumentParser):
    """Usage errors exit with 5: schedulers read 2 as a partial failure."""

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(REFUSED, f"{self.prog}: error: {message}\n")


def add_server_options(parser):
    parser.add_argument(
        "--server",
        help=f"Duckpad URL (default: DUCKPAD_SERVER, otherwise the local instance at {LOCAL_SERVER})",
    )
    parser.add_argument(
        "--token-file",
        type=Path,
        help="File containing the API token (default: the DUCKPAD_TOKEN environment variable)",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="Allow plain HTTP to another computer, which sends the token unencrypted",
    )


def server_address(parser, args):
    """The validated server URL, without a trailing slash; a refused address is a usage error.

    A refused address is never quoted back: credentials or a query in it would reach scheduler logs.
    """
    server = (args.server or os.environ.get("DUCKPAD_SERVER") or LOCAL_SERVER).rstrip("/")
    try:
        location = urllib.parse.urlsplit(server)
        hostname = location.hostname
        credentials = location.username is not None or location.password is not None
    except ValueError:
        parser.error("the server must be an http:// or https:// address")
    if location.scheme not in ("http", "https") or not hostname:
        parser.error("the server must be an http:// or https:// address")
    if credentials or location.query or location.fragment:
        parser.error("the server address cannot contain credentials, a query or a fragment")
    if location.scheme == "http" and hostname not in LOOPBACK_HOSTS and not args.insecure:
        parser.error(
            f"plain HTTP would send the API token unencrypted to {hostname}; use HTTPS, "
            "or pass --insecure on a network you trust"
        )
    return server


def api_token(parser, args):
    """The API token from --token-file or DUCKPAD_TOKEN; a missing or malformed one is a usage error.

    The token is never quoted back, even malformed.
    """
    if args.token_file:
        try:
            token = args.token_file.read_text(encoding="utf-8").strip()
        except (OSError, ValueError) as error:
            reason = error.strerror if isinstance(error, OSError) and error.strerror else type(error).__name__
            parser.error(f"cannot read the token file: {reason}")
    else:
        token = os.environ.get("DUCKPAD_TOKEN", "").strip()
    if not token:
        parser.error("set DUCKPAD_TOKEN or pass --token-file")
    if not API_TOKEN.fullmatch(token):
        parser.error("the token must be a Duckpad API token: dpk_ followed by letters, digits, - or _")
    return token
