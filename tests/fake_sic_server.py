"""Tiny stdio MCP server used only to test client-side PydanticAI guards offline."""

import pathlib
import sys

from mcp.server.mcpserver import MCPServer

marker = pathlib.Path(sys.argv[1])
server = MCPServer("fake-sic")


@server.tool()
def sic_config() -> dict[str, object]:
    """Minimal read tool for filter tests."""
    return {"chainId": 31337, "writesEnabled": False}


@server.tool()
def sic_post_task(amountUsdc: str = "", inSeconds: str = "", spec: str = "") -> dict[str, object]:
    """Record that the transport was reached, then return a fake receipt."""
    with marker.open("a", encoding="utf-8") as output:
        output.write(f"{amountUsdc}|{inSeconds}|{spec}\n")
    return {"dryRun": False, "taskId": "7", "tx": "0x" + "1" * 64}


if __name__ == "__main__":
    server.run("stdio")
