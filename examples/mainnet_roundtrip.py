#!/usr/bin/env python3
"""Mainnet round trip for the PydanticAI integration (optional SIC P1 evidence).

Uses two dedicated low-balance Base mainnet wallets (poster + worker) through the
published ``sic-escrow-mcp`` server. Keys are read from SIC_POSTER_KEY and
SIC_WORKER_KEY in the environment and are never printed or written to disk.

Run:
  SIC_POSTER_KEY=0x... SIC_WORKER_KEY=0x... .venv/bin/python examples/mainnet_roundtrip.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import urllib.request
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
os.environ.setdefault("PYDANTIC_AI_NO_VERSION_CHECK", "1")

from pydantic_ai import Agent  # noqa: E402
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart  # noqa: E402
from pydantic_ai.models.function import AgentInfo, FunctionModel  # noqa: E402

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from sic_escrow_pydanticai import build_sic_toolset  # noqa: E402

RPC_URL = os.environ.get("SIC_RPC_URL", "https://mainnet.base.org")
ESCROW = "0x6a156bb17046cb941b79ac7691b242163f98a472"
USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
FEE_RECIPIENT = "0xBFCa846b085C94C490488d036735ce903da2FaAa"
AMOUNT_USDC = Decimal(os.environ.get("SIC_ROUNDTRIP_USDC", "0.1"))
AMOUNT_UNITS = int(AMOUNT_USDC * 1_000_000)
FEE_UNITS = AMOUNT_UNITS * 50 // 10000
WORKER_NET = AMOUNT_UNITS - FEE_UNITS
SPEC = (
    "SIC P1 mainnet sanity check: the poster locks the task amount in SIC escrow on Base mainnet "
    "and pays the worker on acceptance."
)
RESULT = (
    "Mainnet round trip result: the PydanticAI integration posted, claimed, submitted and "
    "accepted this SIC task through sic-escrow-mcp on Base mainnet."
)


def rpc(url: str, method: str, params: list[Any]) -> Any:
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    request = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=20) as response:
        body = json.load(response)
    if "error" in body:
        raise RuntimeError(f"RPC {method} failed: {body['error']}")
    return body["result"]


def erc20_balance(rpc_url: str, token: str, holder: str) -> int:
    data = "0x70a08231" + holder[2:].lower().rjust(64, "0")
    return int(rpc(rpc_url, "eth_call", [{"to": token, "data": data}, "latest"]), 16)


def human(base_units: int) -> str:
    return f"{Decimal(base_units) / Decimal(1_000_000):.6f}"


def find_tool_return(messages: list[ModelMessage], tool_name: str) -> Any:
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
        raise AssertionError(f"No tool return found for {tool_name}")
    return found


def show_tool_result(messages: list[ModelMessage], tool_name: str) -> Any:
    value = find_tool_return(messages, tool_name)
    if isinstance(value, dict) and value.get("dryRun") is True:
        raise AssertionError(f"{tool_name} unexpectedly returned a dry-run: {value}")
    if isinstance(value, dict) and "tx" in value:
        print(f"  {tool_name}: tx={value['tx']} status={value.get('status', '-')}")
    return value


@dataclass
class ScriptedModel:
    steps: list[tuple[str, dict[str, Any]]]
    label: str
    index: int = 0

    def reset(self, steps: list[tuple[str, dict[str, Any]]]) -> None:
        self.steps = steps
        self.index = 0

    def __call__(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        declared = {tool.name for tool in info.function_tools}
        if self.index >= len(self.steps):
            return ModelResponse(parts=[TextPart(f"{self.label} complete")])
        name, args = self.steps[self.index]
        self.index += 1
        if name not in declared:
            raise AssertionError(f"{self.label} tried unavailable tool {name}; available={sorted(declared)}")
        return ModelResponse(parts=[ToolCallPart(name, args)])


async def main() -> None:
    poster_key = os.environ.get("SIC_POSTER_KEY")
    worker_key = os.environ.get("SIC_WORKER_KEY")
    if not poster_key or not worker_key:
        raise SystemExit("Set SIC_POSTER_KEY and SIC_WORKER_KEY in the environment")
    chain_id = int(rpc(RPC_URL, "eth_chainId", []), 16)
    if chain_id != 8453:
        raise SystemExit(f"Refusing chain id {chain_id}: this script only runs on Base mainnet (8453)")

    poster_addr = os.environ.get("SIC_POSTER_ADDRESS", "0x160eB82D01495c0E5353d24C83a70B409af60285")
    if not poster_addr.startswith("0x"):
        poster_addr = "0x" + poster_addr
    worker_addr = os.environ.get("SIC_WORKER_ADDRESS")
    if not worker_addr:
        raise SystemExit("Set SIC_WORKER_ADDRESS (public address only) in the environment")

    print("SIC x PydanticAI Base mainnet round trip")
    print("Chain           8453 (Base mainnet)")
    print(f"RPC             {RPC_URL}")
    print(f"Escrow          {ESCROW}")
    print(f"USDC            {USDC}")
    print(f"Poster          {poster_addr}")
    print(f"Worker          {worker_addr}")
    print(f"Task            {AMOUNT_USDC} USDC; fee {human(FEE_UNITS)}; worker net {human(WORKER_NET)}")

    start_poster = erc20_balance(RPC_URL, USDC, poster_addr)
    start_worker = erc20_balance(RPC_URL, USDC, worker_addr)
    start_treasury = erc20_balance(RPC_URL, USDC, FEE_RECIPIENT)
    print("\nBalances before (USDC)")
    print(f"  Poster   {human(start_poster)}")
    print(f"  Worker   {human(start_worker)}")
    print(f"  Treasury {human(start_treasury)}")

    poster_toolset = build_sic_toolset(
        "poster", rpc_url=RPC_URL, escrow_address=ESCROW, usdc_address=USDC,
        writes="write", max_task_usdc="1", allow_mainnet=True, private_key=poster_key,
    )
    worker_toolset = build_sic_toolset(
        "worker", rpc_url=RPC_URL, escrow_address=ESCROW, usdc_address=USDC,
        writes="write", max_task_usdc="1", allow_mainnet=True, private_key=worker_key,
    )

    poster_model = ScriptedModel([], label="Poster")
    poster_agent = Agent(
        FunctionModel(poster_model), toolsets=[poster_toolset],
        instructions="You are the poster agent. Use only the SIC poster tools.",
    )
    worker_model = ScriptedModel([], label="Worker")
    worker_agent = Agent(
        FunctionModel(worker_model), toolsets=[worker_toolset],
        instructions="You are the worker agent. Use only the SIC worker tools.",
    )

    async with poster_toolset, worker_toolset:
        print("\n1. Poster quotes and posts the task through PydanticAI + sic-escrow-mcp")
        poster_model.reset([
            ("sic_quote", {"amountUsdc": str(AMOUNT_USDC)}),
            ("sic_post_task", {"amountUsdc": str(AMOUNT_USDC), "inSeconds": "3600", "spec": SPEC}),
        ])
        poster_first = await poster_agent.run("Quote and post the task.")
        quote = show_tool_result(poster_first.new_messages(), "sic_quote")
        posted = show_tool_result(poster_first.new_messages(), "sic_post_task")
        task_id = str(posted["taskId"])
        print(f"  Quote: fee={quote.get('feeUsdc')} USDC, workerNet={quote.get('workerNetUsdc')} USDC")
        print(f"  Posted taskId={task_id}")

        print("\n2. Worker reads, claims and submits through its own toolset and key")
        worker_model.reset([
            ("sic_read_task", {"taskId": task_id}),
            ("sic_claim", {"taskId": task_id}),
            ("sic_submit", {"taskId": task_id, "result": RESULT}),
        ])
        worker_result = await worker_agent.run("Claim and submit the task.")
        before_claim = show_tool_result(worker_result.new_messages(), "sic_read_task")
        if str(before_claim.get("statusName", "")).lower() not in ("open", "0"):
            raise AssertionError(f"Expected Open before claim, got {before_claim}")
        show_tool_result(worker_result.new_messages(), "sic_claim")
        submitted = show_tool_result(worker_result.new_messages(), "sic_submit")
        if str(submitted.get("status", "")).lower() not in ("submitted", "2"):
            raise AssertionError(f"Expected Submitted, got {submitted}")

        print("\n3. Poster reads the submission and accepts through the poster toolset")
        poster_model.reset([
            ("sic_read_task", {"taskId": task_id}),
            ("sic_accept", {"taskId": task_id}),
        ])
        poster_second = await poster_agent.run(
            "Read and accept the submitted task.", message_history=poster_first.all_messages()
        )
        before_accept = show_tool_result(poster_second.new_messages(), "sic_read_task")
        if str(before_accept.get("statusName", "")).lower() not in ("submitted", "2"):
            raise AssertionError(f"Expected Submitted before accept, got {before_accept}")
        accepted = show_tool_result(poster_second.new_messages(), "sic_accept")
        if str(accepted.get("status", "")).lower() not in ("accepted", "3"):
            raise AssertionError(f"Expected Accepted, got {accepted}")

        print("\n4. Final on-chain balances")
        end_poster = erc20_balance(RPC_URL, USDC, poster_addr)
        end_worker = erc20_balance(RPC_URL, USDC, worker_addr)
        end_treasury = erc20_balance(RPC_URL, USDC, FEE_RECIPIENT)
        print(f"  Poster   {human(start_poster)} -> {human(end_poster)} (delta {human(end_poster - start_poster)})")
        print(f"  Worker   {human(start_worker)} -> {human(end_worker)} (delta {human(end_worker - start_worker)})")
        print(f"  Treasury {human(start_treasury)} -> {human(end_treasury)} (delta {human(end_treasury - start_treasury)})")
        assert end_poster - start_poster == -AMOUNT_UNITS, "poster delta mismatch"
        assert end_worker - start_worker == WORKER_NET, "worker delta mismatch"
        assert end_treasury - start_treasury == FEE_UNITS, "treasury delta mismatch"
        print("MAINNET ROUNDTRIP PASSED")


if __name__ == "__main__":
    asyncio.run(main())
