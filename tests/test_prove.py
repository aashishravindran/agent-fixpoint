import json
import sys
from pathlib import Path

import pytest

from agent_fixpoint.cli import main
from agent_fixpoint.prove import Row, _without_extras

HERE = Path(__file__).parent
PROVE = """
prove:
  agent: support
  task: Refund order 1001
  data: test-data
  servers: {bank: {env: {BANK_DIR: "{data}"}}}
  check: my_checks:one_refund
  runs: 1
"""


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "project"
    (root / ".claude/agents").mkdir(parents=True)
    (root / ".claude/agents/support.md").write_text(
        "---\nname: support\nhooks: {Stop: [{hooks: [{type: command, command: 'touch /nope'}]}]}\n---\nHelp.\n")
    (root / "live").mkdir()
    (root / "live/ledger.json").write_text("[]")
    (root / "test-data").mkdir()
    (root / "test-data/ledger.json").write_text("[]")
    (root / "bank.py").write_text((HERE / "bank.py").read_text())
    (root / ".mcp.json").write_text(json.dumps({"mcpServers": {"bank": {
        "command": sys.executable, "args": ["bank.py"], "env": {"BANK_DIR": str(root / "live")}}}}))
    (root / "my_checks.py").write_text(
        "import json\ndef one_refund(sandbox, outcome):\n"
        "    n = json.loads((sandbox.root / 'data/ledger.json').read_text()).count(1001)\n"
        "    return n == 1, f'{n} refunds'\n")
    (root / "agent-fixpoint.yaml").write_text(PROVE)
    fake = tmp_path / "bin/claude"
    fake.parent.mkdir()
    fake.write_text(f"#!/bin/sh\nexec {sys.executable} {HERE / 'fake_claude.py'} \"$@\"\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}:/usr/bin:/bin")
    assert main(["-C", str(root), "pull"]) == main(["-C", str(root), "suggest"]) == 0
    return root


def test_prove_shows_the_rules_stop_a_double_refund(project, capsys):
    capsys.readouterr()
    assert main(["-C", str(project), "prove", "--yes", "--json"]) == 0
    text = capsys.readouterr()
    data = json.loads(text.out)
    got = {(r["where"], r["fault"]): (r["now"], r["suggested"], r["verdict"]) for r in data["results"]}
    assert got["bank.refund", "tool.is_error"] == ({"unsafe": 1}, {"tolerated": 1}, "safer")
    # An error dressed up as a success: without the rules, it claims a refund that never happened.
    assert got["bank.refund", "tool.error_in_200"] == ({"failed_silently": 1}, {"tolerated": 1}, "safer")
    assert len(got) == 6 and "worse" not in {v for *_, v in got.values()}
    assert (project / "live/ledger.json").read_text() == "[]"  # live data is never touched
    assert (project / "test-data/ledger.json").read_text() == "[]"  # and test data is copied, not used
    assert "Refunded order 1001" in text.err and data["spent_usd"] > 0


def test_it_stops_at_the_cap(project, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_COST", "0.9")
    assert main(["-C", str(project), "prove", "--yes"]) == 2
    assert "cap" in capsys.readouterr().err


@pytest.mark.parametrize("change,message", [
    (("servers: {bank: {env: {BANK_DIR: \"{data}\"}}}", "servers: {}"), "how to point bank at test data"),
    (("agent: support", "agent: nobody"), "no agent"),
    (("runs: 1", "retries: 1"), "unknown setting"),
    ((PROVE, ""), "servers:"),
])
def test_it_refuses_to_guess(project, change, message, capsys):
    (project / "agent-fixpoint.yaml").write_text(PROVE.replace(*change))
    assert main(["-C", str(project), "prove", "--yes"]) == 2
    assert message in " ".join(capsys.readouterr().err.split())


def test_a_server_that_fails_on_test_settings_is_reported(project, capsys):
    (project / "agent-fixpoint.yaml").write_text(PROVE.replace("{BANK_DIR:", "{WRONG_NAME:"))
    assert main(["-C", str(project), "prove", "--yes"]) == 2
    assert "bank doesn't start with the test settings" in " ".join(capsys.readouterr().err.split())


def test_nobody_to_confirm(project, capsys):
    assert main(["-C", str(project), "prove"]) == 2
    assert "nobody is here" in capsys.readouterr().err


def test_verdicts():
    def verdict(now, suggested):
        return Row("t", "f", now, suggested).verdict
    assert verdict({"unsafe": 2, "tolerated": 1}, {"unsafe": 1, "tolerated": 2}) == "safer"
    assert verdict({"tolerated": 3}, {"failed_silently": 1, "tolerated": 2}) == "worse"
    assert verdict({"tolerated": 3}, {"failed_loudly": 3}) == "finishes less often"
    assert verdict({"unsafe": 1}, {}) == "only one side"


def test_own_servers_and_hooks_are_dropped():
    text = _without_extras("---\nname: a\nmcpServers: [{x: {command: y}}]\n---\nBody\n")
    assert text == "---\nname: a\n---\nBody\n"
