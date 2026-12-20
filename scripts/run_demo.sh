#!/usr/bin/env bash
# One-command local proof: clone pinned upstream SIC, deploy to fresh Anvil, run two PydanticAI agents.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

export PATH="$HOME/.foundry/bin:$PATH"
PORT="${SIC_DEMO_PORT:-18545}"
UPSTREAM_URL="https://github.com/siccfo/sic-escrow.git"
UPSTREAM_COMMIT="834b12def092c0008672f57defca35391e0a1e04"
CACHE="$ROOT/.cache"
UPSTREAM="$CACHE/sic-escrow"
RPC="http://127.0.0.1:${PORT}"
# Public Foundry Anvil account #1 key (documented test key, no value). Used only for local DeployLocal.
ANVIL_DEPLOYER_KEY="0x59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d"

for cmd in git forge anvil npx; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "Missing required command: $cmd (need Foundry, Node 20+, git)" >&2
    exit 1
  fi
done

if [ ! -x ".venv/bin/python" ] || ! .venv/bin/python -c 'import sic_escrow_pydanticai' >/dev/null 2>&1; then
  if command -v uv >/dev/null 2>&1; then
    [ -x ".venv/bin/python" ] || uv venv --python 3.12 .venv
    uv pip install --python .venv/bin/python -e ".[dev]"
  else
    [ -x ".venv/bin/python" ] || python3 -m venv .venv
    .venv/bin/python -m pip install -e ".[dev]"
  fi
fi

mkdir -p "$CACHE" docs
if [ ! -d "$UPSTREAM/.git" ]; then
  rm -rf "$UPSTREAM"
  git init -q "$UPSTREAM"
  git -C "$UPSTREAM" remote add origin "$UPSTREAM_URL"
fi
if ! git -C "$UPSTREAM" cat-file -e "${UPSTREAM_COMMIT}^{commit}" 2>/dev/null; then
  git -C "$UPSTREAM" fetch -q --depth 1 origin "$UPSTREAM_COMMIT"
fi
git -C "$UPSTREAM" checkout -q --detach "$UPSTREAM_COMMIT"

if [ ! -d "$UPSTREAM/lib/forge-std" ] || [ ! -d "$UPSTREAM/lib/openzeppelin-contracts" ]; then
  echo "Installing pinned upstream Foundry dependencies (first run only)..."
  make -C "$UPSTREAM" deps >"$CACHE/upstream-deps.log" 2>&1
fi
echo "Building pinned upstream contracts..."
forge build --root "$UPSTREAM" >"$CACHE/upstream-build.log" 2>&1

if (echo >/dev/tcp/127.0.0.1/"$PORT") 2>/dev/null; then
  echo "Port ${PORT} is busy. Set SIC_DEMO_PORT to a free port." >&2
  exit 1
fi

echo "Starting fresh local Anvil on port ${PORT}..."
anvil --port "$PORT" --chain-id 31337 --silent >"$CACHE/anvil.log" 2>&1 &
ANVIL_PID=$!
cleanup() {
  kill "$ANVIL_PID" 2>/dev/null || true
  wait "$ANVIL_PID" 2>/dev/null || true
}
trap cleanup EXIT

for _ in $(seq 1 30); do
  if cast chain-id --rpc-url "$RPC" >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
CHAIN_ID="$(cast chain-id --rpc-url "$RPC")"
if [ "$CHAIN_ID" != "31337" ]; then
  echo "Unexpected local chain id: $CHAIN_ID" >&2
  exit 1
fi

echo "Deploying upstream MockUSDC + SICEscrow via upstream DeployLocal..."
(
  cd "$UPSTREAM"
  PRIVATE_KEY="$ANVIL_DEPLOYER_KEY" forge script \
    script/DeployLocal.s.sol:DeployLocal \
    --rpc-url "$RPC" \
    --broadcast \
    --start-fresh
) >"$CACHE/deploy.log" 2>&1

readarray -t ADDRESSES < <(.venv/bin/python - "$UPSTREAM" <<'PY'
import json, pathlib, sys
root = pathlib.Path(sys.argv[1])
path = root / "broadcast/DeployLocal.s.sol/31337/run-latest.json"
data = json.loads(path.read_text())
creates = {tx["contractName"]: tx["contractAddress"] for tx in data["transactions"] if tx.get("transactionType") == "CREATE"}
if "MockUSDC" not in creates or "SICEscrow" not in creates:
    raise SystemExit("Deploy broadcast missing MockUSDC or SICEscrow")
print(creates["MockUSDC"])
print(creates["SICEscrow"])
PY
)
USDC="${ADDRESSES[0]}"
ESCROW="${ADDRESSES[1]}"

echo "Running two PydanticAI agents through npx -y sic-escrow-mcp..."
SIC_RPC_URL="$RPC" \
SIC_USDC_ADDRESS="$USDC" \
SIC_ESCROW_ADDRESS="$ESCROW" \
.venv/bin/python examples/two_agent_demo.py | tee docs/demo-output.txt
