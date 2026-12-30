"""Does the advice work? Break the agent's tools with and without it, and compare the grades.

agent-breakpoint does the breaking and grading. This only prepares two copies of the agent, points
its MCP servers at test data, and reads two JSON reports.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from agent_fixpoint.claude_run import MCP, SPEC, spent
from agent_fixpoint.setups import Server, Setup, _expand
from agent_fixpoint.tools import Tool, list_tools

CONFIG = "agent-fixpoint.yaml"
# The failures retry rules are about. agent-breakpoint has more; these keep the cost down.
FAULTS = ("tool.is_error", "tool.timeout", "tool.error_in_200")
DANGEROUS = ("failed_silently", "unsafe")
KEYS = {"agent", "task", "data", "servers", "check", "runs", "max_usd", "model"}


@dataclass
class Plan:
    task: str
    servers: dict[str, dict[str, Any]]
    agent: str | None = None
    data: Path | None = None
    check: str | None = None
    runs: int = 3
    max_usd: float = 2.0
    model: str | None = None


def example(setup: Setup) -> str:
    agents = [f.stem for f in setup.files if f.parts[0] == ".claude"]
    lines = [f"# {CONFIG}", "prove:"]
    if agents:
        lines.append(f"  agent: {agents[0]}")
    lines += ["  task: Refund order 1001            # a normal request that uses the risky tool",
              "  data: test-data                    # a folder, copied fresh for every run",
              "  servers:                           # how to point EVERY server at test data"]
    lines += [f'    {json.dumps(s.name)}: {{env: {{DATA_DIR: "{{data}}"}}}}' for s in setup.servers]
    lines += ["  # check: checks:one_refund         # optional: check(sandbox, outcome) -> bool or (bool, message)"]
    return "\n".join(lines)


def load(root: Path, setup: Setup) -> Plan:
    path = root / CONFIG
    raw = (yaml.safe_load(path.read_text()) or {}).get("prove") if path.exists() else None
    if not isinstance(raw, dict):
        raise ValueError(f"prove needs to know how to run on test data. Put this in {CONFIG} and edit it:\n\n"
                         + example(setup))
    if unknown := set(raw) - KEYS:
        raise ValueError(f"unknown setting in {CONFIG}: {', '.join(sorted(unknown))}")
    if not raw.get("task"):
        raise ValueError(f"{CONFIG} needs a task")
    servers = raw.get("servers") or {}
    missing = [s.name for s in setup.servers if not isinstance(servers.get(s.name), dict)]
    if missing:
        raise ValueError(f"say how to point {', '.join(missing)} at test data, under servers: in {CONFIG}. "
                         "prove calls tools for real, so it won't guess")
    if extra := set(servers) - {s.name for s in setup.servers}:
        raise ValueError(f"not in this project's MCP config: {', '.join(sorted(extra))}")
    data = root / raw["data"] if raw.get("data") else None
    if data and not data.is_dir():
        raise ValueError(f"no folder {data}")
    agents = [f.stem for f in setup.files if f.parts[0] == ".claude"]
    if raw.get("agent") and raw["agent"] not in agents:
        raise ValueError(f"no agent {raw['agent']!r} in .claude/agents")
    if not raw.get("agent") and agents:
        raise ValueError(f"say which agent to run in {CONFIG}: {', '.join(agents)}")
    return Plan(raw["task"], servers, raw.get("agent"), data, raw.get("check"),
                int(raw.get("runs", 3)), float(raw.get("max_usd", 2.0)), raw.get("model"))


def _server_spec(root: Path, command: list[str], test: dict[str, Any]) -> dict[str, Any]:
    """The server, on test data. Its usual ``env`` is left out: that is where live settings are."""
    if test.get("command"):
        command = test["command"] if isinstance(test["command"], list) else [test["command"]]
        command = [_expand(str(x)) for x in command]

    def absolute(arg: str) -> str:  # it is started from another folder
        if ("/" in arg or "." in arg) and "{data}" not in arg and (root / arg).exists():
            return os.path.abspath(root / arg)  # not resolve(): a venv's python is a link and must stay one
        return arg

    return {"command": absolute(command[0]), "args": [absolute(a) for a in command[1:]],
            "env": {k: _expand(str(v)) for k, v in (test.get("env") or {}).items()}}


def test_tools(root: Path, setup: Setup, plan: Plan, home: Path) -> list[Tool]:
    """The tools, from servers started the way the runs will start them. Never with live settings."""
    data = home / "check-data"
    shutil.copytree(plan.data, data) if plan.data else data.mkdir()
    tools = []
    for s in setup.servers:
        spec = json.loads(json.dumps(_server_spec(root, s.command, plan.servers[s.name]))
                          .replace("{data}", json.dumps(str(data))[1:-1]))
        test = Server(s.name, [spec["command"], *spec["args"]], spec["env"], str(home))
        tools += list_tools(test, root)
        if test.skipped:
            raise ValueError(f"{s.name} doesn't start with the test settings in {CONFIG}: {test.skipped}")
    return tools


def _without_extras(text: str) -> str:
    """An agent file without its own servers and hooks: those would run outside the test setup."""
    m = re.match(r"---\r?\n(.*?)\r?\n---", text, re.DOTALL)
    meta = yaml.safe_load(m[1]) if m else None
    if not isinstance(meta, dict) or not {"mcpServers", "hooks"} & set(meta):
        return text
    kept = {k: v for k, v in meta.items() if k not in ("mcpServers", "hooks")}
    return f"---\n{yaml.safe_dump(kept, sort_keys=False)}---{text[m.end():]}"


class Side:
    """One copy of the agent and its agent-breakpoint config."""

    def __init__(self, name: str, home: Path, root: Path, setup: Setup, plan: Plan, files: dict[str, str],
                 tools: list[Tool], spend: Path) -> None:
        self.dir = home / name
        for rel, text in files.items():
            f = self.dir / "agent" / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(_without_extras(text))
        (self.dir / "agent").mkdir(parents=True, exist_ok=True)
        specs = {s.name: _server_spec(root, s.command, plan.servers[s.name]) for s in setup.servers}
        (self.dir / "mcp.json").write_text(json.dumps({"mcpServers": specs}))
        spec = {"agent": plan.agent, "model": plan.model, "data": str(plan.data.resolve()) if plan.data else None,
                "project": str(self.dir / "agent"), "spend": str(spend), "max_usd": plan.max_usd,
                "claude": shutil.which("claude")}
        (self.dir / "spec.json").write_text(json.dumps(spec))
        scenario: dict[str, Any] = {"name": "prove", "task": {"prompt": plan.task},
                                    "seed": "agent_fixpoint.claude_run:seed"}
        if plan.check:
            scenario["invariants"] = [plan.check]
        (self.dir / "agent-breakpoint.yaml").write_text(yaml.safe_dump({
            "entrypoint": "agent_fixpoint.claude_run:run",
            "python_path": [str(root)],
            "env": {SPEC: str(self.dir / "spec.json")},
            "mcp_config": {"path": "mcp.json", "env": MCP},
            "mcp": [{"name": s.name, "destructive": [t.name for t in tools if t.server == s.name and t.kind == "once"]}
                    for s in setup.servers],
            "scenarios": [scenario],
            "budgets": {"wall_clock_s": 600},
            "tiers": {"prove": {"runs": plan.runs, "max_cells": 400, "busiest": None}},
        }))

    def breakpoint(self, *args: str) -> subprocess.CompletedProcess:
        # Its command line and JSON report are its stable surface; nothing else of it is used here.
        # Absolute -c and a neutral cwd keep files in the user's project from shadowing modules.
        return subprocess.run([sys.executable, "-c", "import sys; from agent_breakpoint.cli import main; "
                               "sys.exit(main(sys.argv[1:]))", "-c", str(self.dir / "agent-breakpoint.yaml"), *args],
                              cwd=self.dir, capture_output=True, text=True, env={**os.environ, "COLUMNS": "200"})

    def grade(self) -> dict[str, Any]:
        out = self.dir / "matrix.json"
        done = self.breakpoint("run", "prove", "-q", "--json", str(out),
                               "--cells", ",".join(f"*|{f}|*" for f in FAULTS))
        if not out.exists():
            raise ValueError(f"agent-breakpoint failed:\n{(done.stderr or done.stdout).strip()[-1500:]}")
        return json.loads(out.read_text())


@dataclass
class Row:
    where: str
    fault: str
    now: dict[str, int] = field(default_factory=dict)  # grade -> how many runs
    suggested: dict[str, int] = field(default_factory=dict)

    @staticmethod
    def bad(grades: dict[str, int]) -> float:
        n = sum(grades.values())
        return sum(grades.get(g, 0) for g in DANGEROUS) / n if n else 0.0

    @property
    def verdict(self) -> str:
        if not self.now or not self.suggested:
            return "only one side"  # the agent took a different path, so there is nothing to compare
        before, after = self.bad(self.now), self.bad(self.suggested)
        if after != before:
            return "safer" if after < before else "worse"
        done = [g.get("tolerated", 0) / sum(g.values()) for g in (self.now, self.suggested)]
        return "same" if done[0] == done[1] else "finishes less often" if done[1] < done[0] else "finishes more often"


def compare(now: dict[str, Any], suggested: dict[str, Any]) -> list[Row]:
    rows: dict[str, Row] = {}
    for side, matrix in (("now", now), ("suggested", suggested)):
        for c in matrix["cells"]:
            row = rows.setdefault(c["key"], Row(c["boundary"].removeprefix("tool:"), c["fault_ids"][0]))
            setattr(row, side, c["stats"]["distribution"])
    return [rows[k] for k in sorted(rows)]


def grade_both(sides: list[Side], spend: Path) -> tuple[list[dict[str, Any]], bool]:
    with ThreadPoolExecutor(2) as pool:
        reports = list(pool.map(Side.grade, sides))
    return reports, any(r["capped"] for r in spent(spend))
