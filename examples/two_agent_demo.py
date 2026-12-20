#!/usr/bin/env python3
"""Two real PydanticAI agents settle a SIC task through sic-escrow-mcp on local Anvil.

Run through ``./scripts/run_demo.sh`` for a one-command local deployment and demo.

Required env:
  SIC_RPC_URL, SIC_ESCROW_ADDRESS, SIC_USDC_ADDRESS

The Anvil development keys below are public Foundry test keys and hold no value.
The script refuses any chain id other than 31337/1337 before creating either agent.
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

# Public Foundry development accounts. These keys are published in the Foundry book.
ANVIL_TREASURY = "0x70997970C51812dc3A010C7d01b50e0d17dc79C8"
ANVIL_POSTER = "0x90F79bf6EB2c4f870365E785982E1f101E93b906"
ANVIL_WORKER = "0x15d34AAf54267DB7D7c367839AAf71A00a2C6A65"
ANVIL_POSTER_KEY = "0x7c852118294e51e653712a81e05800f419141751be58f605c371e15141b007a6"
ANVIL_WORKER_KEY = "0x47e179ec197488593b187f80a00eb0da91f1b9d0b13f8733639f19c30a34926a"

TASK_USDC = Decimal("5")
TASK_BASE_UNITS = 5_000_000
FEE_BPS = 50
EXPECTED_FEE = 25_000
EXPECTED_WORKER_NET = 4_975_000
POSTER_MINT = 10_000_000_000
SPEC = "Summarize SIC escrow in two sentences and return the exact result."
RESULT = (
    "SIC locks USDC in escrow until the poster accepts the worker's submitted result. "
    "Acceptance pays the worker amount minus the 0.50% fee."
)


def rpc(url: str, method: str, params: list[Any]) -> Any:
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    request = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as response:
        body = json.load(response)
    if "error" in body:
        raise RuntimeError(f"RPC {method} failed: {body['error']}")
    return body["result"]


def erc20_balance(rpc_url: str, token: str, holder: str) -> int:
    data = "0x70a08231" + holder[2:].lower().rjust(64, "0")
    raw = rpc(rpc_url, "eth_call", [{"to": token, "data": data}, "latest"])
    return int(raw, 16)


def human(base_units: int) -> str:
    return f"{Decimal(base_units) / Decimal(1_000_000):.6f}"


def new_messages(result: Any) -> list[ModelMessage]:
    return list(result.new_messages())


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
    """Deterministic FunctionModel driver: calls the scripted tools, then returns text."""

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
            raise AssertionError(
                f"{self.label} tried forbidden/unavailable tool {name}; available={sorted(declared)}"
            )
        return ModelResponse(parts=[ToolCallPart(name, args)])


async def main() -> None:
    rpc_url = os.environ.get("SIC_RPC_URL", "http://127.0.0.1:18545")
    escrow = os.environ["SIC_ESCROW_ADDRESS"]
    usdc = os.environ["SIC_USDC_ADDRESS"]
    chain_id = int(rpc(rpc_url, "eth_chainId", []), 16)
    if chain_id not in (31337, 1337):
        raise SystemExit(
            f"Refusing chain id {chain_id}: this demo uses public Anvil keys and only runs on local Anvil"
        )

    print("SIC x PydanticAI local two-agent demo")
    print(f"Chain           {chain_id} (Anvil)")
    print(f"RPC             {rpc_url}")
    print(f"Escrow          {escrow}")
    print(f"USDC            {usdc}")
    print(f"Poster agent    {ANVIL_POSTER} (Anvil #3)")
    print(f"Worker agent    {ANVIL_WORKER} (Anvil #4)")
    print(f"Treasury        {ANVIL_TREASURY} (Anvil #1)")
    print(f"Task            {TASK_USDC} USDC, fee {FEE_BPS} bps, local Anvil only")

    start_poster = erc20_balance(rpc_url, usdc, ANVIL_POSTER)
    start_worker = erc20_balance(rpc_url, usdc, ANVIL_WORKER)
    start_treasury = erc20_balance(rpc_url, usdc, ANVIL_TREASURY)
    start_escrow = erc20_balance(rpc_url, usdc, escrow)
    if (start_poster, start_worker, start_treasury, start_escrow) != (POSTER_MINT, 0, 0, 0):
        raise AssertionError(
            "Expected a fresh local deployment: poster=10000 USDC, worker/treasury/escrow=0. "
            f"Got {(start_poster, start_worker, start_treasury, start_escrow)}"
        )
    print("\nBalances before")
    for label, value in (
        ("Poster", start_poster),
        ("Worker", start_worker),
        ("Treasury", start_treasury),
        ("Escrow", start_escrow),
    ):
        print(f"  {label:<9} {human(value)} USDC")

    poster_toolset = build_sic_toolset(
        "poster",
        rpc_url=rpc_url,
        escrow_address=escrow,
        usdc_address=usdc,
        writes="write",
        max_task_usdc="5",
        private_key=ANVIL_POSTER_KEY,
    )
    worker_toolset = build_sic_toolset(
        "worker",
        rpc_url=rpc_url,
        escrow_address=escrow,
        usdc_address=usdc,
        writes="write",
        max_task_usdc="5",
        private_key=ANVIL_WORKER_KEY,
    )

    poster_model = ScriptedModel(
        [
            ("sic_quote", {"amountUsdc": "5"}),
            (
                "sic_post_task",
                {"amountUsdc": "5", "inSeconds": "3600", "spec": SPEC},
            ),
        ],
        label="Poster",
    )
    poster_agent = Agent(
        FunctionModel(poster_model),
        toolsets=[poster_toolset],
        instructions="You are the poster agent. Use only the SIC poster tools to hire and pay a worker.",
    )
    worker_model = ScriptedModel([], label="Worker")
    worker_agent = Agent(
        FunctionModel(worker_model),
        toolsets=[worker_toolset],
        instructions="You are the worker agent. Use only the SIC worker tools to discover, claim, and submit.",
    )

    async with poster_toolset, worker_toolset:
        print("\n1. Poster quotes and posts the task through PydanticAI + sic-escrow-mcp")
        poster_first = await poster_agent.run(
            "Quote a 5 USDC task, then post it with the given specification and a one-hour deadline."
        )
        quote = show_tool_result(new_messages(poster_first), "sic_quote")
        if quote.get("fee") != str(EXPECTED_FEE) or quote.get("workerNet") != str(EXPECTED_WORKER_NET):
            raise AssertionError(f"Unexpected quote: {quote}")
        posted = show_tool_result(new_messages(poster_first), "sic_post_task")
        task_id = str(posted["taskId"])
        print(f"  Quote: fee={quote['feeUsdc']} USDC, workerNet={quote['workerNetUsdc']} USDC")
        print(f"  Posted taskId={task_id}")

        after_post_escrow = erc20_balance(rpc_url, usdc, escrow)
        print(f"  Escrow now holds {human(after_post_escrow)} USDC")

        print("\n2. Worker reads, claims, and submits through its own PydanticAI toolset and key")
        worker_model.reset(
            [
                ("sic_read_task", {"taskId": task_id}),
                ("sic_claim", {"taskId": task_id}),
                ("sic_submit", {"taskId": task_id, "result": RESULT}),
            ]
        )
        worker_result = await worker_agent.run(
            f"Discover task {task_id}, claim it, and submit the completed result."
        )
        task_before = show_tool_result(new_messages(worker_result), "sic_read_task")
        if task_before.get("statusName") != "Open":
            raise AssertionError(f"Expected Open task before claim, got {task_before}")
        show_tool_result(new_messages(worker_result), "sic_claim")
        submitted = show_tool_result(new_messages(worker_result), "sic_submit")
        if submitted.get("status") != "Submitted":
            raise AssertionError(f"Expected Submitted after submit, got {submitted}")

        print("\n3. Poster reads the submission and accepts through the poster toolset")
        poster_model.reset(
            [
                ("sic_read_task", {"taskId": task_id}),
                ("sic_accept", {"taskId": task_id}),
            ]
        )
        poster_second = await poster_agent.run(
            f"Read task {task_id}, verify it is Submitted, then accept and pay the worker.",
            message_history=poster_first.all_messages(),
        )
        before_accept = show_tool_result(new_messages(poster_second), "sic_read_task")
        if before_accept.get("statusName") != "Submitted":
            raise AssertionError(f"Expected Submitted before accept, got {before_accept}")
        accepted = show_tool_result(new_messages(poster_second), "sic_accept")
        if accepted.get("status") != "Accepted":
            raise AssertionError(f"Expected Accepted after accept, got {accepted}")

        print("\n4. Read final state back on-chain")
        # One extra read-only worker call confirms the final lifecycle name from chain.
        worker_model.reset([("sic_read_task", {"taskId": task_id})])
        final_read = await worker_agent.run(
            f"Read task {task_id} and report its final lifecycle status.",
        )
        final_state = find_tool_return(new_messages(final_read), "sic_read_task")
        print(f"  Task {task_id} status={final_state.get('statusName')}")
        if final_state.get("statusName") != "Accepted":
            raise AssertionError(f"Final status is not Accepted: {final_state}")
        if str(final_state.get("feeBpsSnapshot")) != str(FEE_BPS):
            raise AssertionError(f"Fee snapshot mismatch: {final_state}")
        if final_state.get("worker", "").lower() != ANVIL_WORKER.lower():
            raise AssertionError(f"Worker address mismatch: {final_state}")

    end_poster = erc20_balance(rpc_url, usdc, ANVIL_POSTER)
    end_worker = erc20_balance(rpc_url, usdc, ANVIL_WORKER)
    end_treasury = erc20_balance(rpc_url, usdc, ANVIL_TREASURY)
    end_escrow = erc20_balance(rpc_url, usdc, escrow)

    print("\nBalances after acceptance")
    print(f"  Poster   {human(start_poster)} -> {human(end_poster)} USDC (delta {human(end_poster - start_poster)})")
    print(f"  Worker   {human(start_worker)} -> {human(end_worker)} USDC (delta +{human(end_worker - start_worker)})")
    print(f"  Treasury {human(start_treasury)} -> {human(end_treasury)} USDC (delta +{human(end_treasury - start_treasury)})")
    print(f"  Escrow   {human(start_escrow)} -> {human(end_escrow)} USDC")

    checks = {
        "poster delta == -5 USDC": end_poster - start_poster == -TASK_BASE_UNITS,
        "worker delta == +4.975 USDC": end_worker - start_worker == EXPECTED_WORKER_NET,
        "treasury delta == +0.025 USDC": end_treasury - start_treasury == EXPECTED_FEE,
        "escrow drained to zero": end_escrow == 0,
        "conservation": end_poster + end_worker + end_treasury + end_escrow == start_poster,
    }
    for label, passed in checks.items():
        print(f"  [{'PASS' if passed else 'FAIL'}] {label}")
    if not all(checks.values()):
        raise AssertionError("Settlement assertions failed")
    print("\nDEMO PASSED: two PydanticAI agents settled a 5 USDC SIC task through sic-escrow-mcp.")


if __name__ == "__main__":
    asyncio.run(main())
