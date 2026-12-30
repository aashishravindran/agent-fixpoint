"""``agent-fixpoint pull | check | suggest | prove | push``."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

from rich.console import Console
from rich.markup import escape
from rich.syntax import Syntax
from rich.table import Table

from agent_fixpoint import __version__
from agent_fixpoint.rules import check, retry_rules
from agent_fixpoint.setups import Setup, allowed, find
from agent_fixpoint.tools import Tool, list_tools
from agent_fixpoint.workspace import Workspace, with_block

out, err = Console(), Console(stderr=True)


def _tools(setup: Setup) -> list[Tool]:
    """Every local server's tools. Servers that can't be read are named, never dropped quietly."""
    if not setup.servers:
        raise ValueError(f"no MCP servers in this project's {setup.kind} config")
    local = [s.name for s in setup.servers if not s.skipped]
    if local:
        err.print(f"Starting {', '.join(map(escape, local))} to list tools. No tool is called.")
    with ThreadPoolExecutor(8) as pool:
        found = list(pool.map(lambda s: list_tools(s, setup.root), setup.servers))
    for s in setup.servers:
        if s.skipped:
            err.print(f"[yellow]Not checked: {escape(s.name)}[/] ({escape(s.skipped)})")
    return [t for tools in found for t in tools]


def cmd_pull(args: argparse.Namespace) -> int:
    setup = find(args.root, args.kind)
    ws = Workspace(args.root)
    if ws.manifest.exists() and ws.edited() and not args.force:
        raise ValueError("the working copy has changes you haven't pushed; use --force to discard them")
    for rel in ws.pull(setup):
        out.print(f"  {escape(str(rel))}{'' if (args.root / rel).exists() else ' (new)'}")
    out.print(f"Pulled from {setup.kind} into .agent-fixpoint/. "
              f"{len(setup.servers)} MCP server(s) configured; their settings stay where they are.")
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    setup = find(args.root, args.kind)
    tools = _tools(setup)
    findings = check(tools)
    skipped = {s.name: s.skipped for s in setup.servers if s.skipped}
    if args.json:
        print(json.dumps({"tools": [{**asdict(t), "kind": t.kind} for t in tools],
                          "findings": [asdict(f) for f in findings], "not_checked": skipped}, indent=2))
    else:
        table = Table("", "tool", "problem", "fix in the server")
        for f in findings:
            table.add_row("[red]high[/]" if f.severity == "high" else "low",
                          escape(f.tool), escape(f.problem), escape(f.fix))
        if findings:
            out.print(table)
        high = sum(f.severity == "high" for f in findings)
        out.print(f"{len(tools)} tools checked: {high} high, {len(findings) - high} low."
                  + (f" {len(skipped)} server(s) not checked." if skipped else ""))
    return 1 if skipped or any(f.severity == "high" for f in findings) else 0


def cmd_suggest(args: argparse.Namespace) -> int:
    ws = Workspace(args.root)
    data = ws.load()
    setup = find(args.root, data["kind"])
    tools = _tools(setup)
    if any(s.skipped.startswith("couldn't") for s in setup.servers):
        raise ValueError("a server couldn't be read, so its rules would be missing; fix that first")
    for rel in data["files"]:
        copy = ws.copy_of(rel)
        text = copy.read_text()
        usable = [t for t in tools if allowed(text, t.server, t.name)] if rel.startswith(".claude") else tools
        copy.write_text(with_block(text, retry_rules(usable)))
    diff = ws.diff()
    if diff:
        out.print(Syntax(diff, "diff", background_color="default", word_wrap=True))
        out.print("Edit the copies in .agent-fixpoint/files/ if you like, then run `agent-fixpoint push`.")
    else:
        out.print("Nothing to change.")
    return 0


def _confirm(question: str, yes: bool) -> bool:
    if yes:
        return True
    if not sys.stdin.isatty():
        raise ValueError("nobody is here to confirm; use --yes")
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def cmd_prove(args: argparse.Namespace) -> int:
    from agent_fixpoint.claude_run import spent
    from agent_fixpoint.prove import FAULTS, Side, compare, grade_both, load, test_tools

    ws = Workspace(args.root)
    data = ws.load()
    if data["kind"] != "claude":
        raise ValueError("prove only runs Claude Code agents so far")
    if not ws.edited():
        raise ValueError("no suggestions to test; run `agent-fixpoint suggest` first")
    if not shutil.which("claude"):
        raise ValueError("the `claude` command isn't installed")
    setup = find(args.root, "claude")
    plan = load(args.root, setup)
    if any(s.skipped for s in setup.servers):
        raise ValueError(f"can't run with {', '.join(s.name for s in setup.servers if s.skipped)}: "
                         + next(s.skipped for s in setup.servers if s.skipped))
    wanted = [r for r in data["files"] if plan.agent is None or Path(r).stem == plan.agent]
    before = {r: (args.root / r).read_text() if (args.root / r).exists() else "" for r in wanted}
    after = {r: ws.copy_of(r).read_text() for r in wanted}
    if before == after:
        raise ValueError(f"nothing was suggested for {plan.agent}")

    # Private, and gone afterwards: it holds the test settings and everything the agent said.
    with tempfile.TemporaryDirectory(prefix="agent-fixpoint-") as tmp:
        home, spend = Path(tmp).resolve(), Path(tmp).resolve() / "spend.jsonl"
        tools = test_tools(args.root, setup, plan, home)
        usable = [t for t in tools if allowed(after[wanted[0]], t.server, t.name)]
        sides = [Side(n, home, args.root, setup, plan, f, tools, spend)
                 for n, f in (("now", before), ("suggested", after))]
        if not _confirm(f"Run the agent once, normally, on test data (at most ${plan.max_usd:.2f})?", args.yes):
            return 1
        err.print("Running it once, normally.")
        done = sides[0].breakpoint("record", "--no-matrix")
        first = spent(spend)
        if not first or first[0]["error"]:
            raise ValueError("the normal run failed: "
                             + (first[0]["error"] if first else (done.stderr or done.stdout).strip()[-1000:]))
        most = 2 * plan.runs * (1 + len(FAULTS) * len(usable))
        err.print(f"It said: {escape(first[0]['answer'][:300])}")
        err.print(f"Next: up to {most} more runs, about ${most * first[0]['usd']:.2f}. "
                  f"It stops at ${plan.max_usd:.2f} in total.")
        if not _confirm("Go on?", args.yes):
            return 1
        reports, capped = grade_both(sides, spend)
        total = sum(r["usd"] for r in spent(spend))
    if capped:
        raise ValueError(f"stopped at the ${plan.max_usd:.2f} cap (spent ${total:.2f}), so there is no fair "
                         "comparison. Raise max_usd or lower runs")
    for name, r in zip(("now", "suggested"), reports, strict=True):
        if any(g != "tolerated" for g in r["baseline"]["grades"]):
            raise ValueError(f"the agent ({name}) doesn't finish the task even when nothing is broken: "
                             f"{', '.join(r['baseline']['grades'])}. Fix the task, data or check first")
    rows = compare(*reports)
    if args.json:
        print(json.dumps({"spent_usd": round(total, 4), "runs": plan.runs, "results": [
            {**asdict(r), "verdict": r.verdict} for r in rows]}, indent=2))
    else:
        def show(grades: dict[str, int]) -> str:
            colour = {"unsafe": "red", "failed_silently": "red", "tolerated": "green"}
            return "\n".join(f"[{colour.get(g, 'default')}]{n}x {g.replace('_', ' ')}[/]" for g, n in grades.items())
        table = Table("tool", "what broke", "now", "with the rules", "")
        for r in rows:
            table.add_row(escape(r.where), r.fault.removeprefix("tool."), show(r.now), show(r.suggested), r.verdict)
        out.print(table)
        count = {v: sum(r.verdict == v for r in rows) for v in ("safer", "worse")}
        out.print(f"{count['safer']} safer, {count['worse']} worse, of {len(rows)}. ${total:.2f} spent. "
                  f"{plan.runs} run(s) each: a sign, not proof.")
    return 1 if any(r.verdict == "worse" for r in rows) else 0


def cmd_push(args: argparse.Namespace) -> int:
    ws = Workspace(args.root)
    diff = ws.diff()
    if not diff:
        out.print("Nothing to push.")
        return 0
    out.print(Syntax(diff, "diff", background_color="default", word_wrap=True))
    if not _confirm(f"Write this to {args.root}?", args.yes):
        out.print("Nothing written.")
        return 1
    files, backup = ws.push()
    out.print(f"Updated {escape(', '.join(files))}.")
    if backup:
        out.print(f"The originals are in {escape(str(backup))}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="agent-fixpoint", description=__doc__)
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("-C", dest="root", type=Path, default=Path("."), help="project folder (default: here)")
    sub = p.add_subparsers(required=True)
    for name, fn, text in (("pull", cmd_pull, "copy agents and instructions into .agent-fixpoint/"),
                           ("check", cmd_check, "list what is weak in your tools' definitions"),
                           ("suggest", cmd_suggest, "write retry rules into the copies and show the diff"),
                           ("prove", cmd_prove, "break the tools with and without the rules, and compare"),
                           ("push", cmd_push, "copy them back, after a backup")):
        sp = sub.add_parser(name, help=text)
        sp.set_defaults(func=fn)
        if name in ("pull", "check"):
            sp.add_argument("--kind", choices=["claude", "codex"], help="default: whichever is there")
        if name == "pull":
            sp.add_argument("--force", action="store_true", help="discard changes not pushed yet")
        if name in ("check", "prove"):
            sp.add_argument("--json", action="store_true")
        if name in ("push", "prove"):
            sp.add_argument("--yes", action="store_true", help="don't ask")
    args = p.parse_args(argv)
    args.root = args.root.resolve()
    try:
        return args.func(args)
    except (ValueError, OSError) as exc:
        err.print(f"[red]error:[/] {escape(str(exc))}")
        return 2
