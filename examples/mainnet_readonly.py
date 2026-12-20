#!/usr/bin/env python3
"""Read-only live check against SIC's Base mainnet deployment through Pydantic AI.

No private key is loaded or forwarded; the toolset is role="readonly" and writes="read-only".
Run: .venv/bin/python examples/mainnet_readonly.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from typing import Any

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
os.environ.setdefault("PYDANTIC_AI_NO_VERSION_CHECK", "1")

from pydantic_ai import Agent  # noqa: E402
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart  # noqa: E402
from pydantic_ai.models.function import AgentInfo, FunctionModel  # noqa: E402

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from sic_escrow_pydanticai import build_sic_toolset  # noqa: E402

RPC_URL = os.environ.get("BASE_RPC_URL", "https://mainnet.base.org")
ESCROW = "0x6a156bb17046cb941b79ac7691b242163f98a472"
USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"


def find_result(messages: list[ModelMessage], tool_name: str) -> Any:
    found: Any = None
    for message in messages:
        for part in getattr(message, "parts", []):
            if getattr(part, "tool_name", None) == tool_name and hasattr(part, "content"):
                content = part.content
                if isinstance(content, str):
                    try:
                        content = json.loads(content)
                    except json.JSONDecodeError:
                        pass
                found = content
    if found is None:
        raise AssertionError(f"No result for {tool_name}")
    return found


class TwoReads:
    def __init__(self) -> None:
        self.steps = [
            ("sic_config", {}),
            ("sic_list_tasks", {}),
        ]
        self.index = 0

    def __call__(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if self.index >= len(self.steps):
            return ModelResponse(parts=[TextPart("read-only check complete")])
        name, args = self.steps[self.index]
        self.index += 1
        return ModelResponse(parts=[ToolCallPart(name, args)])


async def main() -> None:
    toolset = build_sic_toolset(
        "readonly",
        rpc_url=RPC_URL,
        escrow_address=ESCROW,
        usdc_address=USDC,
        writes="read-only",
        max_task_usdc="5",
        allow_mainnet=True,  # sends SIC_MAINNET=true to the child; no key is present
    )
    agent = Agent(
        FunctionModel(TwoReads()),
        toolsets=[toolset],
        instructions="Read the SIC configuration and task list. Do not write.",
    )
    async with toolset:
        result = await agent.run("Show SIC configuration and tasks on Base mainnet.")
    config = find_result(result.all_messages(), "sic_config")
    tasks = find_result(result.all_messages(), "sic_list_tasks")
    output = {
        "network": "Base mainnet (8453)",
        "mode": "read-only (no private key forwarded)",
        "config": config,
        "tasks": tasks,
    }
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
