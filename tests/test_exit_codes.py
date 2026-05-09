from __future__ import annotations

import pytest

from mcpcaller import exit_codes
from mcpcaller.exit_codes import CLIError


def test_constants_have_expected_values() -> None:
    assert exit_codes.OK == 0
    assert exit_codes.TOOL_ERROR == 1
    assert exit_codes.USAGE_ERROR == 2
    assert exit_codes.AUTH_ERROR == 3
    assert exit_codes.TRANSPORT_ERROR == 4
    assert exit_codes.SCHEMA_MISMATCH == 5
    assert exit_codes.SERVER_ERROR_BASE >= 64


def test_server_error_maps_into_safe_range() -> None:
    for code in (-32000, -32603, 1, -10000, 0):
        out = exit_codes.server_error(code)
        assert 64 <= out <= 255


def test_clierror_carries_metadata() -> None:
    err = CLIError("nope", exit_code=3, hint="try X")
    assert err.message == "nope"
    assert err.exit_code == 3
    assert err.hint == "try X"
    assert str(err) == "nope"


def test_clierror_default_exit_code_is_usage() -> None:
    assert CLIError("x").exit_code == exit_codes.USAGE_ERROR


def test_clierror_is_raisable_and_catchable() -> None:
    with pytest.raises(CLIError) as ctx:
        raise CLIError("oops", exit_code=7)
    assert ctx.value.exit_code == 7
