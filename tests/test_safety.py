"""Unit tests for role, write-mode, mainnet, key, and spend-cap safety gates."""

from __future__ import annotations

from decimal import Decimal

import pytest

from sic_escrow_pydanticai import (
    READ_TOOLS,
    ROLE_WRITE_TOOLS,
    SicConfigError,
    SicSettings,
    SicSpendLimitError,
    allowed_tools,
    check_post_amount,
    mainnet_enabled,
)

ADDR = "0x" + "a" * 40
KEY = "0x" + "1" * 64


def base_settings(**overrides: object) -> SicSettings:
    values: dict[str, object] = {
        "rpc_url": "http://127.0.0.1:18545",
        "escrow_address": ADDR,
        "usdc_address": ADDR,
        "writes": "read-only",
    }
    values.update(overrides)
    return SicSettings(**values)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("role", "expected_writes", "expected_count"),
    [
        ("readonly", 0, 5),
        ("poster", 7, 12),
        ("worker", 3, 8),
        ("arbiter", 1, 6),
        ("all", 10, 15),
    ],
)
def test_role_scoped_tools(role: str, expected_writes: int, expected_count: int) -> None:
    read_only = allowed_tools(role, "read-only")  # type: ignore[arg-type]
    assert read_only == READ_TOOLS
    exposed = allowed_tools(role, "dry-run")  # type: ignore[arg-type]
    assert len(exposed) == expected_count
    assert len(exposed - READ_TOOLS) == expected_writes
    write_tools = ROLE_WRITE_TOOLS[role]
    assert "sic_post_task" not in read_only
    assert "sic_accept" not in read_only


def test_worker_cannot_accept_and_arbiter_cannot_post() -> None:
    worker = allowed_tools("worker", "write")
    arbiter = allowed_tools("arbiter", "write")
    assert "sic_accept" not in worker
    assert "sic_resolve" not in worker
    assert "sic_post_task" not in arbiter
    assert "sic_resolve" in arbiter
    assert "sic_accept" in allowed_tools("poster", "write")


def test_unknown_role_or_mode_rejected() -> None:
    with pytest.raises(SicConfigError):
        allowed_tools("intruder", "read-only")  # type: ignore[arg-type]
    with pytest.raises(SicConfigError):
        allowed_tools("poster", "invalid")  # type: ignore[arg-type]


def test_write_mode_requires_valid_key_and_hides_it_in_repr() -> None:
    with pytest.raises(SicConfigError):
        base_settings(writes="write")
    with pytest.raises(SicConfigError):
        base_settings(writes="write", private_key="0x1234")
    settings = base_settings(writes="write", private_key=KEY)
    assert KEY not in repr(settings)
    assert settings.mcp_env()["SIC_PRIVATE_KEY"] == KEY
    assert settings.mcp_env()["SIC_MCP_ALLOW_WRITES"] == "true"


def test_readonly_and_dry_run_never_forward_private_key() -> None:
    for mode in ("read-only", "dry-run"):
        settings = base_settings(writes=mode, private_key=KEY)
        env = settings.mcp_env()
        assert "SIC_PRIVATE_KEY" not in env
        assert env["SIC_MCP_ALLOW_WRITES"] == "false"


def test_mainnet_is_refused_unless_explicitly_enabled() -> None:
    settings = base_settings()
    assert "SIC_MAINNET" not in settings.mcp_env()
    mainnet = base_settings(allow_mainnet=True)
    assert mainnet.mcp_env()["SIC_MAINNET"] == "true"


@pytest.mark.parametrize(
    ("env_value", "explicit", "expected"),
    [
        (None, None, False),
        ("false", None, False),
        ("1", None, False),
        ("true", None, True),
        ("TRUE", None, True),
        (" true ", None, True),
        ("true", False, False),
        (None, True, True),
        ("false", True, True),
    ],
)
def test_sic_mainnet_env_literal_and_explicit_override(
    monkeypatch: pytest.MonkeyPatch,
    env_value: str | None,
    explicit: bool | None,
    expected: bool,
) -> None:
    if env_value is None:
        monkeypatch.delenv("SIC_MAINNET", raising=False)
    else:
        monkeypatch.setenv("SIC_MAINNET", env_value)
    assert mainnet_enabled(explicit) is expected


@pytest.mark.parametrize(
    "amount",
    ["0", "0.0", "5.000001", "100.1", "-1", "1.0000001", "1,5", "nan", ""],
)
def test_invalid_or_over_cap_decimal_is_rejected(amount: str) -> None:
    with pytest.raises(SicSpendLimitError):
        check_post_amount({"amountUsdc": amount}, Decimal("5"))


@pytest.mark.parametrize(
    "args",
    [
        {"amount": "5000001"},
        {"amount": "0"},
        {"amount": "-5"},
        {"amount": "5.5"},
        {"amount": True},
        {"amountUsdc": "5", "amount": "5000000"},
        {},
    ],
)
def test_invalid_or_over_cap_base_units_and_ambiguity_rejected(args: dict[str, object]) -> None:
    with pytest.raises(SicSpendLimitError):
        check_post_amount(args, Decimal("5"))


def test_exact_cap_boundary_is_allowed() -> None:
    check_post_amount({"amountUsdc": "5"}, Decimal("5"))
    check_post_amount({"amountUsdc": "5.0"}, Decimal("5"))
    check_post_amount({"amount": "5000000"}, Decimal("5"))
    check_post_amount({"amount": 5_000_000}, Decimal("5"))


def test_config_rejects_malformed_addresses_and_caps() -> None:
    with pytest.raises(SicConfigError):
        base_settings(escrow_address="0x123")
    with pytest.raises(SicConfigError):
        base_settings(max_task_usdc="0")
    with pytest.raises(SicConfigError):
        base_settings(max_task_usdc="100.000001")
    with pytest.raises(SicConfigError):
        base_settings(rpc_url="file:///tmp/socket")
