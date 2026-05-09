"""Stable exit code contract for mcpcaller — see README ("Exit codes" section)."""

from __future__ import annotations

OK = 0
TOOL_ERROR = 1
USAGE_ERROR = 2
AUTH_ERROR = 3
TRANSPORT_ERROR = 4
SCHEMA_MISMATCH = 5

# Server-defined errors map to >=64.
SERVER_ERROR_BASE = 64


def server_error(jsonrpc_code: int) -> int:
    """Map a JSON-RPC error code into the >=64 server-error range."""
    offset = abs(jsonrpc_code) % 192  # keep within 64..255
    return SERVER_ERROR_BASE + offset


class CLIError(Exception):
    """Raised by command implementations to abort with a specific exit code.

    ``www_authenticate`` carries the raw header from a 401 response when the
    error originated from an HTTP transport. Auth flows look at it to extract
    the ``resource_metadata`` URL and ``scope`` parameter per RFC 9728.
    """

    def __init__(
        self,
        message: str,
        exit_code: int = USAGE_ERROR,
        hint: str | None = None,
        www_authenticate: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.exit_code = exit_code
        self.hint = hint
        self.www_authenticate = www_authenticate
