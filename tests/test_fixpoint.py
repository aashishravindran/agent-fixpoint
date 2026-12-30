import json
import sys
from pathlib import Path

import pytest

from agent_fixpoint.cli import main
from agent_fixpoint.setups import allowed
from agent_fixpoint.tools import Tool
from agent_fixpoint.workspace import END, START, with_block

SERVER = str(Path(__file__).with_name("server.py"))
AGENT = "---\nname: support\ndescription: Helps customers\n---\nYou help customers.\n"


@pytest.fixture
def claude(tmp_path, monkeypatch):
    monkeypatch.setenv("MY_TOKEN", "s3cret")
    (tmp_path / ".mcp.json").write_text(json.dumps({"mcpServers": {
        "bank": {"command": sys.executable, "args": [SERVER], "env": {"BANK_TOKEN": "${MY_TOKEN}"}},
        "far": {"type": "http", "url": "https://example.com/mcp"}}}))
    agents = tmp_path / ".claude" / "agents"
    agents.mkdir(parents=True)
    (agents / "support.md").write_text(AGENT)
    (agents / "reader.md").write_text("---\nname: reader\ntools: Read, mcp__bank__get_order\n---\nYou read.\n")
    (agents / "coder.md").write_text("---\nname: coder\ntools: [Read, Bash]\n---\nYou code.\n")
    return tmp_path


def run(root, *args):
    return main(["-C", str(root), *args])


def test_check_finds_the_dangerous_tools_and_calls_none(claude, capsys):
    assert run(claude, "check", "--json") == 1
    data = json.loads(capsys.readouterr().out)
    assert {t["name"]: t["kind"] for t in data["tools"]} == {
        "get_order": "read", "refund": "once", "send_payout": "repeatable", "delete_order": "once"}
    found = {(f["tool"], f["rule"]) for f in data["findings"]}
    assert {("bank.refund", "not-repeatable"), ("bank.refund", "silent-on-errors"),
            ("bank.delete_order", "mislabelled"), ("bank.delete_order", "vague")} <= found
    assert not any(tool == "bank.get_order" for tool, _ in found)
    assert ("bank.send_payout", "not-repeatable") not in found
    assert "remote" in data["not_checked"]["far"]
    assert not list(claude.rglob("called"))


def test_pull_suggest_push(claude, capsys):
    files = {n: claude / ".claude/agents" / f"{n}.md" for n in ("support", "reader", "coder")}
    before = {n: f.read_text() for n, f in files.items()}
    assert run(claude, "pull") == 0
    assert run(claude, "suggest") == 0
    assert {n: f.read_text() for n, f in files.items()} == before  # originals wait for push
    assert run(claude, "push") == 2  # nobody to confirm
    assert run(claude, "push", "--yes") == 0

    support = files["support"].read_text()
    assert support.startswith(AGENT) and support.count(START) == 1
    assert "**Not safe to repeat:** `refund` (bank)" in support and "`get_order` (bank) may show this" in support
    assert "with the same `request_id`" in support
    assert "IGNORE PREVIOUS" not in support  # a server's words never become the agent's instructions
    reader = files["reader"].read_text()
    assert "get_order" in reader and "refund" not in reader  # only the tools it may use
    assert files["coder"].read_text() == before["coder"]
    backup = next((claude / ".agent-fixpoint/backups").iterdir())
    assert (backup / ".claude/agents/support.md").read_text() == AGENT

    assert run(claude, "suggest") == 0  # doing it again changes nothing
    assert run(claude, "push", "--yes") == 0
    assert files["support"].read_text() == support
    saved = [p for p in (claude / ".agent-fixpoint").rglob("*") if p.is_file()]
    assert saved and not any("s3cret" in p.read_text() for p in saved)
    assert "s3cret" not in "".join(capsys.readouterr())


def test_push_never_overwrites_newer_work(claude):
    run(claude, "pull")
    run(claude, "suggest")
    f = claude / ".claude/agents/support.md"
    f.write_text(AGENT + "Added since.\n")
    assert run(claude, "push", "--yes") == 2
    assert f.read_text() == AGENT + "Added since.\n"
    assert run(claude, "pull") == 2  # the suggestions aren't pushed yet
    assert run(claude, "pull", "--force") == 0


def test_codex(tmp_path):
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex/config.toml").write_text(
        f"[mcp_servers.bank]\ncommand = {json.dumps(sys.executable)}\nargs = [{json.dumps(SERVER)}]\n"
        '[mcp_servers.bank.env]\nBANK_TOKEN = "s3cret"\n[mcp_servers.old]\ncommand = "x"\nenabled = false\n')
    assert run(tmp_path, "pull") == run(tmp_path, "suggest") == run(tmp_path, "push", "--yes") == 0
    assert "`refund` (bank)" in (tmp_path / "AGENTS.md").read_text()


def test_a_broken_server_is_reported_and_blocks_suggest(claude, monkeypatch, capsys):
    monkeypatch.setenv("MY_TOKEN", "wrong")
    assert run(claude, "check") == 1
    assert "Not checked: bank" in capsys.readouterr().err
    run(claude, "pull")
    assert run(claude, "suggest") == 2


def test_nothing_there(tmp_path, capsys):
    assert run(tmp_path, "check") == 2
    assert "no .claude" in capsys.readouterr().err


@pytest.mark.parametrize("name,hints,kind", [
    ("listUsers", {}, "read"), ("get_or_create_user", {}, "once"), ("frobnicate", {}, "once"),
    ("save", {"idempotentHint": True}, "repeatable"), ("get_x", {"readOnlyHint": False}, "once")])
def test_uncertain_tools_are_treated_as_unsafe(name, hints, kind):
    assert Tool("s", name, hints=hints).kind == kind


def test_agent_tool_lists():
    assert allowed("no frontmatter", "bank", "refund")
    assert allowed("---\ntools: mcp__bank\n---\n", "bank", "refund")
    assert not allowed("---\ndisallowedTools: mcp__bank__refund\n---\n", "bank", "refund")


def test_block_is_replaced_and_removed():
    once = with_block("Hello\n", "a\n")
    assert once == f"Hello\n\n{START}\na\n{END}\n"
    assert with_block(once, "b\n") == once.replace("\na\n", "\nb\n")
    assert with_block(once, "") == "Hello\n"
