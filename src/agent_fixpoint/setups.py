"""Where Claude Code and Codex keep agents, instructions and MCP servers, inside one project."""

from __future__ import annotations

import json
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass
class Server:
    name: str
    command: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict, repr=False)  # may hold secrets: never print or save
    cwd: str | None = None
    skipped: str = ""  # why it can't be checked


@dataclass
class Setup:
    kind: str  # "claude" or "codex"
    root: Path
    servers: list[Server]
    files: list[Path]  # instruction files suggestions can go in, relative to root


def _expand(value: str) -> str:
    """``${VAR}``, ``${VAR:-default}`` and ``$VAR``, as in .mcp.json."""
    return re.sub(r"\$(?:\{(\w+)(?::-([^}]*))?\}|(\w+))",
                  lambda m: os.environ.get(m[1] or m[3], m[2] if m[2] is not None else m[0]), value)


def _server(name: str, raw: dict[str, Any]) -> Server:
    if raw.get("enabled") is False:
        return Server(name, skipped="turned off in the config")
    if not raw.get("command"):
        return Server(name, skipped="remote servers aren't supported yet")
    env = {k: _expand(str(v)) for k, v in (raw.get("env") or {}).items()}
    return Server(name, [_expand(str(x)) for x in [raw["command"], *(raw.get("args") or [])]], env, raw.get("cwd"))


def frontmatter(text: str) -> dict[str, Any]:
    m = re.match(r"---\r?\n(.*?)\r?\n---", text, re.DOTALL)
    try:
        data = yaml.safe_load(m[1]) if m else None
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def _claude(root: Path) -> Setup:
    path = root / ".mcp.json"
    raw = json.loads(path.read_text()).get("mcpServers") or {} if path.exists() else {}
    agents = sorted(p.relative_to(root) for p in (root / ".claude" / "agents").rglob("*.md"))
    for rel in agents:  # an agent can define servers of its own
        listed = frontmatter((root / rel).read_text()).get("mcpServers") or []
        for item in listed if isinstance(listed, list) else [listed]:
            if isinstance(item, dict):
                raw = {**{k: v for k, v in item.items() if isinstance(v, dict)}, **raw}
    return Setup("claude", root, [_server(n, v) for n, v in raw.items()], agents or [Path("CLAUDE.md")])


def _codex(root: Path) -> Setup:
    path = root / ".codex" / "config.toml"
    raw = tomllib.loads(path.read_text()).get("mcp_servers") or {} if path.exists() else {}
    return Setup("codex", root, [_server(n, v) for n, v in raw.items()], [Path("AGENTS.md")])


def find(root: Path, kind: str | None = None) -> Setup:
    has = {"claude": (root / ".claude").exists() or (root / ".mcp.json").exists(),
           "codex": (root / ".codex").exists()}
    if kind is None:
        found = [k for k, there in has.items() if there]
        if len(found) != 1:
            raise ValueError(f"found {' and '.join(found) or 'no .claude, .mcp.json or .codex'} in {root}; "
                             "use --kind claude or --kind codex" if found else
                             f"no .claude, .mcp.json or .codex in {root}")
        kind = found[0]
    return {"claude": _claude, "codex": _codex}[kind](root)


def allowed(text: str, server: str, tool: str) -> bool:
    """Whether a Claude agent file lets the agent use this MCP tool."""
    meta = frontmatter(text)

    def names(key: str) -> list[str] | None:
        v = meta.get(key)
        return None if v is None else [x.strip() for x in v.split(",")] if isinstance(v, str) else list(map(str, v))

    def hit(rules: list[str]) -> bool:
        full = f"mcp__{server}__{tool}"
        return any(r in ("*", full, f"mcp__{server}", f"mcp__{server}__*") for r in rules)

    tools = names("tools")
    return (tools is None or hit(tools)) and not hit(names("disallowedTools") or [])
