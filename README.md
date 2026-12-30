# agent-fixpoint

**Find the tools your coding agent could misuse, and give it safer retry rules.**

When a tool call fails, an agent usually tries again. For a search, that's fine. For a refund, it can
pay twice. agent-fixpoint reads your MCP tools' definitions, points out the risky ones, and writes
retry rules into your Claude Code agents or Codex instructions.

Checking and suggesting use no model and cost nothing. They start your local MCP servers to ask which
tools they have, and **never call a tool**. `prove` then runs your agent on test data, to see whether the
rules help.

> Early version, not on PyPI yet.

## Use

Run these in a project with a `.claude/`, `.mcp.json` or `.codex/`:

```bash
agent-fixpoint check      # what is weak in your tools' definitions
agent-fixpoint pull       # copy your agents and instructions into .agent-fixpoint/
agent-fixpoint suggest    # write retry rules into the copies, and show the diff
agent-fixpoint prove      # optional: break the tools with and without the rules, and compare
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

## Does it work? `prove`

```
┃ tool        ┃ what broke   ┃ now                ┃ with the rules ┃       ┃
│ bank.refund │ error_in_200 │ 1x failed silently │ 1x tolerated   │ safer │
│ bank.refund │ is_error     │ 1x unsafe          │ 1x tolerated   │ safer │
│ bank.refund │ timeout      │ 1x tolerated       │ 1x tolerated   │ same  │
```

*(The real `claude` program with a scripted model, to show the output. Your agent's results will differ.)*

It runs your Claude Code agent with [agent-breakpoint](https://pypi.org/project/agent-breakpoint/), which
makes each tool fail in three ways: an error after the work was done, no answer, and an error that looks
like a success. It exits with 1 if the rules made anything worse.

**This calls tools for real and uses a real model**, so it needs test data and a budget:

```yaml
# agent-fixpoint.yaml
prove:
  agent: support                  # which .claude/agents file
  task: Refund order 1001         # a normal request that uses the risky tool
  data: test-data                 # a folder, copied fresh for every run
  servers:                        # how to point EVERY server at test data
    bank: {env: {BANK_DIR: "{data}"}}
  check: checks:one_refund        # optional but worth it: check(sandbox, outcome) -> bool or (bool, message)
  runs: 3
  max_usd: 2.0
```

* It won't start until every server has an entry. A server's normal `env` is not used, so list what it needs.
  `command` can be replaced too. Anything already set in your shell is still visible to the server, so
  don't run it in a shell with live credentials.
* The agent gets only its MCP tools: no shell, no file edits, and no hooks from the agent file.
* It runs once normally, shows the likely cost, asks, and stops at `max_usd`. Costs are what Claude Code reports.
* In `check`, your data is in `sandbox.root / "data"`.
* A few runs are a sign, not proof: models vary.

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
* **`prove` runs Claude Code agents only**, not Codex yet.

MIT licensed.
