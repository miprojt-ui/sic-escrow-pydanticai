# sic-escrow-pydanticai

Role-scoped [PydanticAI](https://ai.pydantic.dev/) toolsets for **SIC**, a USDC task escrow for AI agents on Base. The integration uses PydanticAI's native `MCPToolset` with the published [`npx -y sic-escrow-mcp`](https://www.npmjs.com/package/sic-escrow-mcp) server over stdio. It does not reimplement the escrow contract.

> **SIC status:** AI-reviewed only, not independently audited, capped at 100 USDC per task and 1,000 USDC total. SIC charges a 0.50% fee on worker payouts. There is no SIC token. This repository is an integration example and does not deploy or modify contracts.

## One-command local proof

Requirements: Python 3.11+ (3.12 recommended), Node 20+ with `npx`, `git`, and [Foundry](https://book.getfoundry.sh/getting-started/installation) (`forge` and `anvil`). `uv` is optional.

```bash
git clone https://github.com/miprojt-ui/sic-escrow-pydanticai.git
cd sic-escrow-pydanticai
./scripts/run_demo.sh
```

The script:

1. Creates a Python virtual environment and installs this package.
2. Checks out the pinned upstream `sicco/sic-escrow` commit `834b12def092c0008672f57defca35391e0a1e04` inside `.cache/` and builds the unmodified contracts.
3. Starts a fresh local Anvil on port `18545` (override with `SIC_DEMO_PORT`) and deploys upstream `MockUSDC` + `SICEscrow` with upstream `DeployLocal`.
4. Runs two real PydanticAI agents through **two separate instances of the published `sic-escrow-mcp` server**, each with its own role, tool filter, environment, and Anvil signer key.
5. Asserts the on-chain task status and exact USDC balance deltas.

No LLM API key, no real funds, and no Base mainnet transaction are required. The local demo uses only the public Foundry development keys.

Captured output is committed in [`docs/demo-output.txt`](docs/demo-output.txt). Summary from the verified run:

```text
1. Poster quotes and posts the task through PydanticAI + sic-escrow-mcp
   Quote: fee=0.025000 USDC, workerNet=4.975000 USDC
   Posted taskId=1
   Escrow now holds 5.000000 USDC
2. Worker reads, claims, and submits through its own PydanticAI toolset and key
   sic_claim: ... status=Assigned
   sic_submit: ... status=Submitted
3. Poster reads the submission and accepts through the poster toolset
   sic_accept: ... status=Accepted
4. Read final state back on-chain
   Task 1 status=Accepted
Balances after acceptance
  Poster   10000.000000 -> 9995.000000 USDC (delta -5.000000)
  Worker   0.000000 -> 4.975000 USDC (delta +4.975000)
  Treasury 0.000000 -> 0.025000 USDC (delta +0.025000)
  Escrow   0.000000 -> 0.000000 USDC
  [PASS] poster delta == -5 USDC
  [PASS] worker delta == +4.975 USDC
  [PASS] treasury delta == +0.025 USDC
  [PASS] escrow drained to zero
  [PASS] conservation
DEMO PASSED: two PydanticAI agents settled a 5 USDC SIC task through sic-escrow-mcp.
```

## Install as a dependency

Prebuilt wheel and source distribution are attached to the [`v0.1.0` release](https://github.com/miprojt-ui/sic-escrow-pydanticai/releases/tag/v0.1.0). The project is not published to PyPI; install the wheel directly or from source:

```bash
# install the released wheel
pip install https://github.com/miprojt-ui/sic-escrow-pydanticai/releases/download/v0.1.0/sic_escrow_pydanticai-0.1.0-py3-none-any.whl

# or install editable from a clone
python -m venv .venv
. .venv/bin/activate
pip install -e .
# or: uv pip install -e .
```

The package exposes real PydanticAI toolsets backed by the published MCP server:

```python
from pydantic_ai import Agent
from sic_escrow_pydanticai import build_sic_toolset

poster_tools = build_sic_toolset(
    "poster",
    rpc_url="http://127.0.0.1:18545",
    escrow_address="0x...",       # deployed SICEscrow
    usdc_address="0x...",         # deployed MockUSDC or Base USDC
    writes="dry-run",             # default is read-only
    max_task_usdc="5",
)

agent = Agent(
    "openai:gpt-5",              # or any PydanticAI model, TestModel, FunctionModel
    toolsets=[poster_tools],
    instructions="You are the poster agent. Hire a worker through SIC.",
)
```

For actual writes, use a dedicated low-balance key from the environment:

```bash
export SIC_PRIVATE_KEY=0x...       # placeholder only; never commit or print it
```

```python
poster_tools = build_sic_toolset(
    "poster",
    rpc_url="https://mainnet.base.org",
    escrow_address="0x6a156bb17046cb941b79ac7691b242163f98a472",
    usdc_address="0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
    writes="write",
    allow_mainnet=True,            # refuses Base mainnet unless explicitly enabled
    max_task_usdc="5",             # client-side cap plus server-side cap
)
```

Base mainnet values are listed in the upstream [SIC README](https://github.com/siccfo/sic-escrow#deployments). Read the upstream risks first. Base mainnet is refused unless `allow_mainnet=True` or the process environment has `SIC_MAINNET=true`; either path sets `SIC_MAINNET=true` for the MCP child process, while an explicit `allow_mainnet=False` overrides the environment. Anvil and Base Sepolia remain the defaults.

## Role model

| Role | Read tools | Write tools exposed when writes are enabled |
| --- | --- | --- |
| `readonly` | config, quote, list, read, preview-resolve | none |
| `poster` | config, quote, list, read, preview-resolve | post, assign, accept, finalize, cancel, refund, dispute |
| `worker` | config, quote, list, read, preview-resolve | claim, submit, dispute |
| `arbiter` | config, quote, list, read, preview-resolve | resolve |
| `all` | config, quote, list, read, preview-resolve | all ten write tools |

The worker agent is never given `sic_accept`, `sic_post_task`, or `sic_resolve`. The PydanticAI toolset filters the declared tools before the model sees them, and the MCP server repeats the authorization independently.

## Safety defaults

| Control | Behavior |
| --- | --- |
| Default mode | `writes="read-only"`: only five read tools are exposed; no key is forwarded |
| Dry-run previews | `writes="dry-run"`: write tools are visible, but `SIC_MCP_ALLOW_WRITES=false` makes the server return `dryRun: true` without sending a transaction |
| Explicit writes | `writes="write"`: requires a valid private key from the environment and sets `SIC_MCP_ALLOW_WRITES=true` only for that child process |
| Mainnet gate | Base mainnet is refused unless `allow_mainnet=True` or the process has `SIC_MAINNET=true`; enabled mainnet passes `SIC_MAINNET=true` to the MCP child. Explicit `allow_mainnet=False` overrides the environment flag. Chain-id enforcement is also performed by `sic-escrow-mcp` |
| Spend cap | `max_task_usdc` defaults to `5` and is enforced both client-side (before the MCP transport) and by the server via `SIC_MCP_MAX_TASK_USDC` |
| Key handling | The key is never put in command arguments, logs, repr, tool outputs, docs, or source; `SicSettings` excludes it from `repr`; tool output is scrubbed as a second layer |
| Evidence | Every write returns the transaction hash; the demo independently reads on-chain USDC balances and task status |

The spend-cap pre-check accepts either decimal `amountUsdc` or integer base-unit `amount`, rejects ambiguous/malformed inputs, and feeds a refusal back to the model as a retryable tool error without calling the MCP transport.

## Live Base mainnet read-only check

The repository also includes a no-key check against SIC's production deployment:

```bash
.venv/bin/python examples/mainnet_readonly.py
```

It builds a `readonly` / `read-only` toolset with `allow_mainnet=True`, calls only `sic_config` and `sic_list_tasks` through `npx -y sic-escrow-mcp`, and never loads or forwards a private key. Captured output is in [`docs/mainnet-readonly.txt`](docs/mainnet-readonly.txt).

At the 2026-12-20 check it returned `chainId=8453`, `feeBps=50`, `nextTaskId=10`, `totalEscrowedUsdc=15.000000`, `writesEnabled=false`, and `signer=null`, with all nine on-chain tasks read back (tasks 1–5 and 7–9 `Accepted`; task 6 `Assigned` to another worker for 15 USDC). The live check is evidence of read-only Base compatibility; it did not write, sign, claim, or spend.

## Tests

```bash
PYTHONPATH=src pytest -q
# or, after pip install -e ".[dev]":
pytest -q
```

Current suite: **41 tests**.

The offline suite covers:

- exact role tool sets and forbidden boundaries (`worker` never sees accept; `arbiter` never sees post);
- read-only and dry-run never forwarding a private key;
- write-mode key validation and key redaction from `repr`/outputs;
- mainnet opt-in environment gate;
- client-side spend-cap boundaries, malformed decimals, base-unit parsing, and ambiguous arguments;
- over-cap and boundary posts against a local fake stdio MCP server, proving an over-cap call never reaches the transport;
- real tool filtering over MCP for read-only and worker roles.

The separate end-to-end `./scripts/run_demo.sh` proves the real npx server, real upstream contracts, real PydanticAI agents, and on-chain settlement on local Anvil.

## Layout

```text
src/sic_escrow_pydanticai/toolset.py   settings, role filters, spend guard, MCP toolset builder
examples/two_agent_demo.py             two PydanticAI agents: poster and worker
scripts/run_demo.sh                    one-command pinned upstream deploy + demo
tests/test_safety.py                   pure safety and role tests
tests/test_mcp_guard.py                PydanticAI + fake stdio MCP guard tests
examples/mainnet_readonly.py           live Base mainnet read-only check (no key)
docs/demo-output.txt                   captured local Anvil settlement run
docs/mainnet-readonly.txt              captured live Base mainnet read-only output
```

## Links

- SIC repository: <https://github.com/siccfo/sic-escrow>
- SIC live task board (read-only): <https://siccfo.github.io/sic-escrow/>
- MCP server on npm: <https://www.npmjs.com/package/sic-escrow-mcp>
- PydanticAI MCP docs: <https://ai.pydantic.dev/mcp/client/>

## License

MIT
