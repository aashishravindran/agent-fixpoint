"""What is weak about a tool definition, and the retry rules to give the agent."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from agent_fixpoint.tools import Tool

SAFE_NAME = re.compile(r"[A-Za-z0-9_.-]{1,128}")
SAYS_WHAT_FAILURE_MEANS = re.compile(r"\b(error|fail|retry|retries|idempoten|timeout|twice|again)", re.IGNORECASE)


@dataclass
class Finding:
    tool: str  # "server.tool"
    rule: str
    severity: str  # "high": can cause real damage. "low": makes mistakes more likely.
    problem: str
    fix: str  # for whoever owns the server


def related_read(tool: Tool, tools: Iterable[Tool]) -> Tool | None:
    """A read tool on the same server that takes one of the same ids, so may show what happened."""
    ids = {p for p in tool.params if p.lower().endswith("id") and p != tool.request_id}
    return next((t for t in tools if t.server == tool.server and t.kind == "read" and ids & set(t.params)), None)


def check(tools: list[Tool]) -> list[Finding]:
    out: list[Finding] = []
    for t in tools:
        def add(rule: str, severity: str, problem: str, fix: str, t: Tool = t) -> None:
            out.append(Finding(f"{t.server}.{t.name}", rule, severity, problem, fix))

        if not SAFE_NAME.fullmatch(t.name):
            add("unsafe-name", "high", "The name has unusual characters, so it is left out of suggestions",
                "Use letters, digits, '_', '-' and '.' only")
        if t.mislabelled:
            add("mislabelled", "high", "It is marked read-only, but its name says it changes something",
                "Correct readOnlyHint, or rename the tool")
        elif "readOnlyHint" not in t.hints:
            add("unmarked", "low", f"It doesn't say whether it changes anything; treated as {t.kind!r}",
                "Set readOnlyHint, and destructiveHint or idempotentHint if it changes something")
        if len(t.description.split()) < 4:
            add("vague", "low", "The description is missing or very short",
                "Say what it does, when to use it, and what it returns")
        if t.kind != "read" and not SAYS_WHAT_FAILURE_MEANS.search(t.description):
            add("silent-on-errors", "low", "It doesn't say what an error means: did the action happen or not?",
                "Say whether the action can have happened when the call fails")
        if t.kind == "once":
            add("not-repeatable", "high", "Calling it again may do the action twice, and nothing prevents that",
                "Accept a request id and ignore repeats, then set idempotentHint")
            if related_read(t, tools) is None:
                add("no-status-check", "low", "No read tool takes the same id, so the agent can't easily check "
                    "whether it worked", "Add a read tool that shows the result of this action")
    names: dict[str, str] = {}
    for t in tools:
        if names.setdefault(t.name, t.server) != t.server:
            out.append(Finding(f"{t.server}.{t.name}", "same-name", "low",
                               f"{names[t.name]!r} has a tool with this name too", "Give them different names"))
    return sorted(out, key=lambda f: (f.severity != "high", f.tool))


def retry_rules(tools: list[Tool]) -> str:
    """Instructions for the agent. Only tool names go in: descriptions come from the server, and
    copying them into an agent's instructions would let a server give it orders."""
    tools = [t for t in tools if SAFE_NAME.fullmatch(t.name) and SAFE_NAME.fullmatch(t.server)]
    if not tools:
        return ""
    label = {(t.server, t.name): f"`{t.name}` ({t.server})" for t in tools}

    def names(kind: str) -> str:
        return ", ".join(label[t.server, t.name] for t in tools if t.kind == kind)

    lines = ["## When a tool call fails", "",
             "An error or a timeout doesn't prove that nothing happened: the action may have gone through.",
             "A successful call can also report a failure in its result, so read it before saying it worked.", ""]
    if names("read"):
        lines.append(f"- **Read-only:** {names('read')}. If one fails, try up to 2 more times, waiting a little "
                     "longer each time. Then say what you couldn't read.")
    for t in (t for t in tools if t.kind == "repeatable"):
        how = f"with the same `{t.request_id}`" if t.request_id and SAFE_NAME.fullmatch(t.request_id) else \
            "with exactly the same input"
        lines.append(f"- **Safe to repeat:** {label[t.server, t.name]}. If it fails, try up to 2 more times {how}.")
    for t in (t for t in tools if t.kind == "once"):
        read = related_read(t, tools)
        how = f" {label[read.server, read.name]} may show this." if read else ""
        lines.append(f"- **Not safe to repeat:** {label[t.server, t.name]}. After an error or timeout, don't call it "
                     f"again until you know the first call did nothing.{how} If you can't tell, stop and ask.")
    lines += ["", "Never report success for an action you couldn't confirm."]
    return "\n".join(lines) + "\n"
