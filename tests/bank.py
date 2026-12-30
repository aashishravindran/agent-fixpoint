"""A stdio MCP bank that keeps refunds in BANK_DIR. It refuses to start anywhere else."""

import json
import os
from pathlib import Path

try:
    from mcp.server.mcpserver import MCPServer
except ImportError:  # SDK 1.x
    from mcp.server.fastmcp import FastMCP as MCPServer
from mcp.types import ToolAnnotations

mcp = MCPServer("bank")
LEDGER = Path(os.environ["BANK_DIR"]) / "ledger.json"


@mcp.tool(annotations=ToolAnnotations.model_validate({"readOnlyHint": True}), structured_output=False)
def get_order(order_id: int) -> str:
    """Look up an order by its id."""
    refunds = json.loads(LEDGER.read_text())
    return json.dumps({"order_id": order_id, "refunded": order_id in refunds})


@mcp.tool(annotations=ToolAnnotations.model_validate({"readOnlyHint": False, "destructiveHint": True}),
          structured_output=False)
def refund(order_id: int) -> str:
    """Refund an order in full."""
    LEDGER.write_text(json.dumps([*json.loads(LEDGER.read_text()), order_id]))
    return json.dumps({"status": "refunded", "order_id": order_id})


if __name__ == "__main__":
    mcp.run()
