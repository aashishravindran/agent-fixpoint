"""Ask local MCP servers which tools they have. Starts each server; never calls a tool."""

from __future__ import annotations

import asyncio
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_fixpoint.setups import Server

READS = {"get", "list", "search", "read", "find", "fetch", "query", "describe", "show", "count", "lookup", "view"}
CHANGES = {"delete", "remove", "create", "update", "write", "send", "refund", "pay", "charge", "transfer", "deploy",
           "drop", "insert", "post", "publish", "cancel", "set", "add", "execute", "run", "move", "merge", "push"}
REQUEST_ID = re.compile(r"idempot|request_?id|client_?token|dedup", re.IGNORECASE)


@dataclass
class Tool:
    server: str
    name: str
    description: str = ""
    params: list[str] = field(default_factory=list)
    hints: dict[str, Any] = field(default_factory=dict)  # MCP annotations that were actually given

    @property
    def words(self) -> list[str]:
        return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", self.name).lower().replace("-", "_").split("_")

    @property
    def mislabelled(self) -> bool:
        return self.hints.get("readOnlyHint") is True and self.words[0] in CHANGES

    @property
    def request_id(self) -> str | None:
        return next((p for p in self.params if REQUEST_ID.search(p)), None)

    @property
    def kind(self) -> str:
        """read, repeatable or once. Anything uncertain is ``once``: a wrong retry costs more than a stop."""
        if self.mislabelled:
            return "once"
        if self.hints.get("readOnlyHint") is True:
            return "read"
        if self.hints.get("idempotentHint") is True or self.request_id:
            return "repeatable"
        if "readOnlyHint" not in self.hints and self.words[0] in READS and not CHANGES & set(self.words):
            return "read"
        return "once"


async def _list(server: Server, root: Path, log: Any) -> list[Tool]:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(command=server.command[0], args=server.command[1:],
                                   env={**os.environ, **server.env}, cwd=root / (server.cwd or "."))
    tools: list[Tool] = []
    async with stdio_client(params, errlog=log) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        page = await session.list_tools()
        for t in page.model_dump(by_alias=True)["tools"]:
            hints = {k: v for k, v in (t.get("annotations") or {}).items() if v is not None}
            tools.append(Tool(server.name, t["name"], (t.get("description") or "").strip(),
                              list((t.get("inputSchema") or {}).get("properties") or {}), hints))
        if page.model_dump(by_alias=True).get("nextCursor"):
            raise RuntimeError("it lists its tools over several pages, which isn't supported yet")
    return tools


def _reason(exc: BaseException) -> str:
    while isinstance(exc, BaseExceptionGroup):
        exc = exc.exceptions[0]
    return "it didn't answer in time" if isinstance(exc, TimeoutError) else f"{type(exc).__name__}: {exc}"


def list_tools(server: Server, root: Path, timeout: float = 30) -> list[Tool]:
    """The server's tools. Sets ``server.skipped`` if they can't be read."""
    if server.skipped:
        return []
    with tempfile.TemporaryFile("w+") as log:
        try:
            return asyncio.run(asyncio.wait_for(_list(server, root, log), timeout))
        except Exception as exc:
            server.skipped = f"couldn't read its tools: {_reason(exc)}"
            return []
