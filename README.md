# agent-fixpoint

**Find the tools your coding agent could misuse, and give it safer retry rules.**

When a tool call fails, an agent usually tries again. For a search, that's fine. For a refund, it can
pay twice. agent-fixpoint reads your MCP tools' definitions, points out the risky ones, and writes
retry rules into your Claude Code agents or Codex instructions.

It uses no model and costs nothing to run. It starts your local MCP servers to ask which tools they
have, and **never calls a tool**.

> Early version, not on PyPI yet.

## Use

Run these in a project with a `.claude/`, `.mcp.json` or `.codex/`:

```bash
agent-fixpoint check      # what is weak in your tools' definitions
agent-fixpoint pull       # copy your agents and instructions into .agent-fixpoint/
agent-fixpoint suggest    # write retry rules into the copies, and show the diff
agent-fixpoint push       # copy them back: shows the diff, asks, and makes a backup
```

`check` exits with 1 if it finds a high-risk problem or couldn't check a server, so it works in CI.
`--json` prints everything. `--kind claude` or `--kind codex` chooses when a project has both.

## What it suggests

| Tool | Treated as | Rule for the agent |
| --- | --- | --- |
| Marked `readOnlyHint`, or unmarked with a name like `get_...` or `list_...` | Read-only | Try up to 2 more times, waiting longer each time |
| Marked `idempotentHint`, or takes a request id | Safe to repeat | Try up to 2 more times with the same request id or input |
| Everything else | Not safe to repeat | Find out what happened first. If you can't, stop and ask |

When it isn't sure, it picks the last row: a wrong retry costs more than a pause.

These rules make a mistake less likely. They can't prevent it: only the server can, by accepting a
request id and ignoring repeats. That is why `check` also says what to fix in the server.

## Where things go

| | Reads servers from | Writes rules to |
| --- | --- | --- |
| Claude Code | `.mcp.json`, and servers defined in an agent file | Each `.claude/agents/*.md` that may use those tools, or `CLAUDE.md` if there are none |
| Codex | `.codex/config.toml` | `AGENTS.md` |

* Rules sit in one marked block. Running it again replaces the block; the rest of the file is untouched.
* `push` refuses if a file changed after you pulled it.
* Only tool names are copied, never their descriptions, so a server can't slip instructions to your agent.
* Server settings can hold secrets, so they are never copied or printed.

## Limits

* **Local (stdio) servers only.** Remote ones are listed as not checked.
* **This project's servers only**, not the ones in your home folder.
* **It trusts what a tool says about itself**, except when a "read-only" tool is named like `delete_...`.
* **It doesn't yet prove the rules help.** That is planned, using
  [agent-breakpoint](https://pypi.org/project/agent-breakpoint/) to grade the agent before and after.

MIT licensed.
