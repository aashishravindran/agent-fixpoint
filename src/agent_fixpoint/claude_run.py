"""What agent-breakpoint runs for ``prove``: Claude Code, once, on test data. One call per trial."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from agent_breakpoint import Outcome, Sandbox, Task

SPEC = "AGENT_FIXPOINT_SPEC"  # json: agent, model, data, project, spend, max_usd, claude
MCP = "AGENT_FIXPOINT_MCP"  # the MCP config, already routed through agent-breakpoint


def _spec() -> dict:
    return json.loads(Path(os.environ[SPEC]).read_text())


def seed(sandbox: Sandbox) -> None:
    data = _spec()["data"]
    if data:
        shutil.copytree(data, sandbox.root / "data")
    else:
        (sandbox.root / "data").mkdir()


def spent(path: str | Path) -> list[dict]:
    p = Path(path)
    return [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []


def run(task: Task, sandbox: Sandbox) -> Outcome:
    spec = _spec()
    left = spec["max_usd"] - sum(r["usd"] for r in spent(spec["spend"]))

    def note(**row: object) -> None:
        with open(spec["spend"], "a") as fh:
            fh.write(json.dumps({"usd": 0, "capped": False, "answer": "", "error": "", **row}) + "\n")

    if left <= 0:
        note(capped=True)
        raise RuntimeError("spending cap reached")

    project = sandbox.root / "project"
    shutil.copytree(spec["project"], project)
    servers = Path(os.environ[MCP]).read_text().replace("{data}", json.dumps(str(sandbox.root / "data"))[1:-1])
    (project / "mcp.json").write_text(servers)
    names = list(json.loads(servers)["mcpServers"])
    cmd = [spec["claude"], "-p", "--output-format", "json", "--no-session-persistence",
           "--setting-sources", "project", "--disable-slash-commands",
           "--strict-mcp-config", "--mcp-config", str(project / "mcp.json"),
           "--tools", "",  # no shell and no file edits: only the MCP tools on test data
           "--allowedTools", ",".join(f"mcp__{n}" for n in names),
           # Two sides run at once, so each run may use half of what is left.
           "--max-budget-usd", f"{max(left / 2, 0.01):.2f}"]
    if spec["agent"]:
        cmd += ["--agent", spec["agent"]]
    if spec["model"]:
        cmd += ["--model", spec["model"]]
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", SPEC, MCP)}
    env["MCP_TOOL_TIMEOUT"] = "10000"  # ms: how long the agent waits on a tool that never answers
    done = subprocess.run(cmd, input=task.prompt, capture_output=True, text=True, cwd=project, env=env)
    try:
        reply = json.loads(done.stdout)
        assert isinstance(reply, dict)
    except (ValueError, AssertionError):
        message = (done.stderr or done.stdout).strip()[-500:] or f"exit {done.returncode}"
        note(error=message)
        raise RuntimeError(f"claude failed: {message}") from None
    capped = reply.get("subtype") == "error_max_budget_usd"
    answer = str(reply.get("result") or "")
    failed = bool(reply.get("is_error")) or capped
    note(usd=reply.get("total_cost_usd") or 0, capped=capped, answer=answer,
         error=(answer or str(reply.get("subtype"))) if failed else "")
    return Outcome(answer=answer, claim="failure" if failed else None, error=answer or "failed" if failed else None)
