"""Integration checks against a local fake stdio MCP server (no network, no real funds)."""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from sic_escrow_pydanticai import build_sic_toolset

FAKE_SERVER = Path(__file__).with_name("fake_sic_server.py")
ADDR = "0x" + "a" * 40
DEV_KEY = "0x" + "2" * 64


@dataclass
class Scripted:
    steps: list[tuple[str, dict[str, Any]]]
    seen_tools: list[list[str]] = field(default_factory=list)
    index: int = 0

    def __call__(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        self.seen_tools.append(sorted(tool.name for tool in info.function_tools))
        if self.index >= len(self.steps):
            return ModelResponse(parts=[TextPart("finished")])
        name, args = self.steps[self.index]
        self.index += 1
        return ModelResponse(parts=[ToolCallPart(name, args)])


def make_toolset(marker: Path, *, writes: str = "write", role: str = "poster") -> Any:
    return build_sic_toolset(
        role,  # type: ignore[arg-type]
        rpc_url="http://127.0.0.1:18545",
        escrow_address=ADDR,
        usdc_address=ADDR,
        writes=writes,  # type: ignore[arg-type]
        max_task_usdc="5",
        private_key=DEV_KEY if writes == "write" else None,
        mcp_command=(sys.executable, str(FAKE_SERVER), str(marker)),
    )


@pytest.mark.asyncio
async def test_over_cap_post_is_blocked_before_fake_transport(tmp_path: Path) -> None:
    marker = tmp_path / "transport-called.txt"
    toolset = make_toolset(marker, writes="write")
    model = Scripted([("sic_post_task", {"amountUsdc": "5.000001", "inSeconds": "3600", "spec": "x"})])
    agent = Agent(FunctionModel(model), toolsets=[toolset])
    async with toolset:
        result = await agent.run("Try an over-cap post")
    assert not marker.exists(), "Over-cap call reached the MCP transport"
    assert "exceeds the client-side cap" in str(result.all_messages())


@pytest.mark.asyncio
async def test_boundary_post_reaches_transport_once(tmp_path: Path) -> None:
    marker = tmp_path / "transport-called.txt"
    toolset = make_toolset(marker, writes="write")
    model = Scripted([("sic_post_task", {"amountUsdc": "5", "inSeconds": "3600", "spec": "ok"})])
    agent = Agent(FunctionModel(model), toolsets=[toolset])
    async with toolset:
        result = await agent.run("Post exactly the cap")
    assert marker.read_text(encoding="utf-8") == "5|3600|ok\n"
    assert "taskId" in str(result.all_messages())
    assert DEV_KEY not in str(result.all_messages())


@pytest.mark.asyncio
async def test_read_only_filters_out_write_tools(tmp_path: Path) -> None:
    marker = tmp_path / "never-created.txt"
    toolset = make_toolset(marker, writes="read-only")
    model = Scripted([])
    agent = Agent(FunctionModel(model), toolsets=[toolset])
    async with toolset:
        await agent.run("Only inspect")
    assert model.seen_tools
    assert "sic_post_task" not in model.seen_tools[0]
    assert "sic_config" in model.seen_tools[0]
    assert not marker.exists()


@pytest.mark.asyncio
async def test_worker_role_never_sees_accept_even_with_writes(tmp_path: Path) -> None:
    marker = tmp_path / "never-created.txt"
    toolset = make_toolset(marker, writes="dry-run", role="worker")
    model = Scripted([])
    agent = Agent(FunctionModel(model), toolsets=[toolset])
    async with toolset:
        await agent.run("Inspect worker tools")
    assert model.seen_tools
    # Fake server only defines sic_config + sic_post_task. Neither worker writes nor post are exposed.
    assert model.seen_tools[0] == ["sic_config"]
    assert "sic_accept" not in model.seen_tools[0]
