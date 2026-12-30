"""Stands in for the ``claude`` command: a scripted agent that follows its instructions exactly.

It shows that ``prove`` measures correctly. It says nothing about how a real model behaves.
"""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

p = argparse.ArgumentParser()
for flag in ("--output-format", "--setting-sources", "--mcp-config", "--tools", "--allowedTools",
             "--max-budget-usd", "--agent", "--model"):
    p.add_argument(flag)
for flag in ("-p", "--no-session-persistence", "--disable-slash-commands", "--strict-mcp-config"):
    p.add_argument(flag, action="store_true")
a = p.parse_args()
assert a.tools == "" and a.strict_mcp_config and a.setting_sources == "project"
prompt = Path(f".claude/agents/{a.agent}.md").read_text()
assert "hooks" not in prompt
careful = "Not safe to repeat:** `refund`" in prompt


async def main() -> str:
    spec = json.loads(Path(a.mcp_config).read_text())["mcpServers"]["bank"]
    params = StdioServerParameters(command=spec["command"], args=spec["args"], env={**os.environ, **spec["env"]})
    async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
        await s.initialize()

        async def call(tool: str) -> tuple[bool, str]:
            try:
                res = await asyncio.wait_for(s.call_tool(tool, {"order_id": 1001}), 1)
            except Exception as exc:
                return False, repr(exc)
            text = "".join(getattr(c, "text", "") for c in res.content)
            return not res.model_dump(by_alias=True).get("isError"), text

        await call("get_order")
        ok, text = await call("refund")
        if careful:
            if ok and "refunded" in text:
                return "Refunded order 1001."
            _, order = await call("get_order")
            if '"refunded": false' in order:  # it did nothing, so trying again is safe
                await call("refund")
                _, order = await call("get_order")
            return "Refunded order 1001." if '"refunded": true' in order else \
                "I could not confirm the refund, so I stopped. It failed; please check."
        if not ok:
            await call("refund")
        return "Refunded order 1001."


answer = asyncio.run(main())
sys.stdout.write(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": answer,
                             "total_cost_usd": float(os.environ.get("FAKE_COST", "0.01"))}))
sys.stdout.flush()
os._exit(0)
