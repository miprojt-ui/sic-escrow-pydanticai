"""Role-scoped PydanticAI toolsets for the SIC escrow MCP server.

The integration deliberately talks to the published ``sic-escrow-mcp`` server over
stdio instead of reimplementing the escrow contract. PydanticAI owns the model
tool loop; this module adds role separation, write/mainnet gates, an independent
client-side spend cap, and key redaction.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from fastmcp.client import Client
from fastmcp.client.transports import StdioTransport
from pydantic_ai.exceptions import ModelRetry
from pydantic_ai.mcp import MCPToolset
from pydantic_ai.toolsets import FilteredToolset

Role = Literal["poster", "worker", "arbiter", "readonly", "all"]
WriteMode = Literal["read-only", "dry-run", "write"]

READ_TOOLS: frozenset[str] = frozenset(
    {
        "sic_config",
        "sic_quote",
        "sic_list_tasks",
        "sic_read_task",
        "sic_preview_resolve",
    }
)

ROLE_WRITE_TOOLS: dict[str, frozenset[str]] = {
    "readonly": frozenset(),
    "poster": frozenset(
        {
            "sic_post_task",
            "sic_assign_worker",
            "sic_accept",
            "sic_finalize",
            "sic_cancel",
            "sic_refund",
            "sic_dispute",
        }
    ),
    "worker": frozenset({"sic_claim", "sic_submit", "sic_dispute"}),
    "arbiter": frozenset({"sic_resolve"}),
    "all": frozenset(
        {
            "sic_post_task",
            "sic_assign_worker",
            "sic_claim",
            "sic_submit",
            "sic_accept",
            "sic_finalize",
            "sic_cancel",
            "sic_refund",
            "sic_dispute",
            "sic_resolve",
        }
    ),
}

_ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
_USDC_DECIMAL_RE = re.compile(r"^\d+(?:\.\d{1,6})?$")
_BASE_UNITS_RE = re.compile(r"^[1-9]\d*$")
_PRIVATE_KEY_RE = re.compile(r"^0x[0-9a-fA-F]{64}$")


class SicConfigError(ValueError):
    """Raised before spawning the MCP server when configuration is unsafe."""


class SicSpendLimitError(ValueError):
    """Raised client-side before an over-cap post reaches the MCP transport."""


def _validate_address(label: str, value: str) -> str:
    if not _ADDRESS_RE.fullmatch(value):
        raise SicConfigError(f"{label} must be a 0x-prefixed 20-byte address")
    return value


def _validate_max_task(value: str | int) -> Decimal:
    raw = str(value).strip()
    if not _USDC_DECIMAL_RE.fullmatch(raw):
        raise SicConfigError("max_task_usdc must be a positive decimal string with at most 6 decimals")
    try:
        amount = Decimal(raw)
    except InvalidOperation as exc:  # pragma: no cover - guarded by regex
        raise SicConfigError("max_task_usdc is not a valid decimal") from exc
    if amount <= 0 or amount > Decimal("100"):
        raise SicConfigError("max_task_usdc must be greater than 0 and no more than the 100 USDC per-task cap")
    return amount


def _redact(value: Any, secret: str | None) -> Any:
    if not secret:
        return value
    if isinstance(value, str):
        return value.replace(secret, "[redacted]")
    if isinstance(value, list):
        return [_redact(item, secret) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact(item, secret) for item in value)
    if isinstance(value, dict):
        return {_redact(key, secret): _redact(item, secret) for key, item in value.items()}
    return value


def check_post_amount(args: dict[str, Any], max_task_usdc: Decimal) -> None:
    """Reject malformed or over-cap post inputs before any MCP transport call."""
    has_base = "amount" in args and args["amount"] is not None
    has_decimal = "amountUsdc" in args and args["amountUsdc"] is not None
    if has_base and has_decimal:
        raise SicSpendLimitError("Pass amount or amountUsdc, not both")
    if not has_base and not has_decimal:
        raise SicSpendLimitError("A task amount is required (amount or amountUsdc)")

    if has_decimal:
        raw_decimal = args["amountUsdc"]
        if not isinstance(raw_decimal, str) or not _USDC_DECIMAL_RE.fullmatch(raw_decimal):
            raise SicSpendLimitError("amountUsdc must be a positive decimal string with at most 6 decimals")
        usdc = Decimal(raw_decimal)
    else:
        raw_base = args["amount"]
        if isinstance(raw_base, bool):
            raise SicSpendLimitError("amount must be positive integer base units")
        raw_base = str(raw_base)
        if not _BASE_UNITS_RE.fullmatch(raw_base):
            raise SicSpendLimitError("amount must be positive integer base units")
        usdc = Decimal(raw_base) / Decimal(1_000_000)

    if usdc <= 0:
        raise SicSpendLimitError("Task amount must be greater than zero")
    if usdc > max_task_usdc:
        raise SicSpendLimitError(
            f"Task of {usdc.normalize()} USDC exceeds the client-side cap of "
            f"{max_task_usdc.normalize()} USDC; no MCP call was sent"
        )


@dataclass(frozen=True)
class SicSettings:
    """Connection and safety settings for one role-scoped SIC toolset.

    ``private_key`` is excluded from ``repr``. It is only passed to the MCP child
    process environment when ``writes == "write"`` and ``allow_writes=True`` is
    represented explicitly by that mode.
    """

    rpc_url: str
    escrow_address: str
    usdc_address: str
    writes: WriteMode = "read-only"
    max_task_usdc: str = "5"
    allow_mainnet: bool = False
    private_key: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not self.rpc_url.startswith(("http://", "https://")):
            raise SicConfigError("rpc_url must be an http(s) URL")
        _validate_address("escrow_address", self.escrow_address)
        _validate_address("usdc_address", self.usdc_address)
        if self.writes not in ("read-only", "dry-run", "write"):
            raise SicConfigError("writes must be 'read-only', 'dry-run', or 'write'")
        _validate_max_task(self.max_task_usdc)
        if self.writes == "write":
            if not self.private_key:
                raise SicConfigError(
                    "writes='write' requires SIC_PRIVATE_KEY from the environment (never pass keys in docs or argv)"
                )
            if not _PRIVATE_KEY_RE.fullmatch(self.private_key):
                raise SicConfigError("SIC_PRIVATE_KEY must be a 0x-prefixed 32-byte hex key (value not shown)")

    @property
    def max_task_decimal(self) -> Decimal:
        return Decimal(self.max_task_usdc)

    @property
    def writes_enabled(self) -> bool:
        return self.writes == "write"

    def mcp_env(self) -> dict[str, str]:
        """Minimal subprocess environment; never includes a key unless writes=='write'."""
        env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": os.environ.get("HOME", ""),
            "SIC_RPC_URL": self.rpc_url,
            "SIC_ESCROW_ADDRESS": self.escrow_address,
            "SIC_USDC_ADDRESS": self.usdc_address,
            "SIC_MCP_ALLOW_WRITES": "true" if self.writes_enabled else "false",
            "SIC_MCP_MAX_TASK_USDC": str(self.max_task_usdc),
        }
        if self.allow_mainnet:
            env["SIC_MAINNET"] = "true"
        if self.writes_enabled and self.private_key:
            env["SIC_PRIVATE_KEY"] = self.private_key
        return env


def mainnet_enabled(explicit: bool | None = None) -> bool:
    """Resolve the Base-mainnet gate.

    Explicit ``allow_mainnet`` wins. When omitted (``None``), the conventional
    ``SIC_MAINNET=true`` environment flag is honored. Everything else fails closed.
    """
    if explicit is not None:
        return bool(explicit)
    return os.environ.get("SIC_MAINNET", "").strip().lower() == "true"


def allowed_tools(role: Role, writes: WriteMode = "read-only") -> frozenset[str]:
    """Return the exact tool names exposed to a PydanticAI agent for this role."""
    if role not in ROLE_WRITE_TOOLS:
        raise SicConfigError(f"Unknown SIC role: {role}")
    if writes == "read-only":
        return READ_TOOLS
    if writes in ("dry-run", "write"):
        return READ_TOOLS | ROLE_WRITE_TOOLS[role]
    raise SicConfigError(f"Unknown write mode: {writes}")


def build_sic_toolset(
    role: Role,
    *,
    rpc_url: str,
    escrow_address: str,
    usdc_address: str,
    writes: WriteMode = "read-only",
    max_task_usdc: str = "5",
    allow_mainnet: bool | None = None,
    private_key: str | None = None,
    mcp_command: tuple[str, ...] = ("npx", "-y", "sic-escrow-mcp"),
) -> FilteredToolset[Any]:
    """Build a PydanticAI toolset backed by the real ``sic-escrow-mcp`` stdio server.

    Security defaults:
    - ``writes='read-only'`` exposes only read tools and never forwards a key.
    - ``writes='dry-run'`` exposes write tools, but the MCP server has writes off
      and returns previews without sending transactions.
    - ``writes='write'`` requires ``SIC_PRIVATE_KEY`` (passed explicitly or from
      the process environment). The key is excluded from repr and only enters the
      child process environment.
    - Base mainnet is refused unless ``allow_mainnet=True`` or the process has
      ``SIC_MAINNET=true``; enabled mainnet sets SIC_MAINNET=true for the MCP child.
      Passing ``allow_mainnet=False`` explicitly overrides the environment flag.
      The published MCP server additionally enforces the chain-id check.
    - Every ``sic_post_task`` call is checked client-side against the cap before
      reaching the transport.
    """
    if len(mcp_command) < 2:
        raise SicConfigError("mcp_command must include an executable and at least one argument")
    if not allowed_tools(role, writes):  # pragma: no cover - defensive validation
        raise SicConfigError("No tools available for this role")

    key = private_key
    if writes == "write" and key is None:
        key = os.environ.get("SIC_PRIVATE_KEY")

    settings = SicSettings(
        rpc_url=rpc_url,
        escrow_address=escrow_address,
        usdc_address=usdc_address,
        writes=writes,
        max_task_usdc=str(max_task_usdc),
        allow_mainnet=mainnet_enabled(allow_mainnet),
        private_key=key if writes == "write" else None,
    )
    permitted = allowed_tools(role, writes)
    cap = settings.max_task_decimal
    secret = settings.private_key

    async def process_tool_call(ctx: Any, call_tool: Any, name: str, args: dict[str, Any]) -> Any:
        if name == "sic_post_task":
            try:
                check_post_amount(args, cap)
            except SicSpendLimitError as exc:
                # Feed the refusal back to the model as a retryable tool error.
                # The MCP transport is never called for an over-cap/malformed post.
                raise ModelRetry(str(exc)) from None
        result = await call_tool(name, args)
        return _redact(result, secret)

    command, *args = mcp_command
    transport = StdioTransport(command, args, env=settings.mcp_env(), keep_alive=True)
    inner = MCPToolset(
        Client(transport),
        id=f"sic-escrow-{role}",
        process_tool_call=process_tool_call,
    )
    return FilteredToolset(inner, lambda _ctx, tool_def: tool_def.name in permitted)


def env_settings_from_process() -> dict[str, Any]:
    """Read conventional SIC_* variables for examples without storing them in files."""
    return {
        "rpc_url": os.environ.get("SIC_RPC_URL", "http://127.0.0.1:18545"),
        "escrow_address": os.environ.get("SIC_ESCROW_ADDRESS", ""),
        "usdc_address": os.environ.get("SIC_USDC_ADDRESS", ""),
        "max_task_usdc": os.environ.get("SIC_MCP_MAX_TASK_USDC", "5"),
        "allow_mainnet": os.environ.get("SIC_MAINNET", "").strip().lower() == "true",
    }
