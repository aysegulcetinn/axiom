# Axiom: adaptive project memory for Claude Code

Axiom gives Claude a memory of **your project** that behaves like a careful colleague:

- It keeps what you decided in passing, with who said it, when, and why.
- It brings that back only where it applies.
- It drops rules once they stop applying.
- It learns from commands that failed.
- It **blocks** a rule that keeps being broken, instead of reminding again.

> **AI interprets, deterministic code verifies and enforces.** The Claude session you are already in understands
> what you meant. Small, standard-library Python hooks check it, store it, scope it, expire it and enforce it.
> No extra model calls, no API keys, no server, no network.

## Install

```bash
/plugin marketplace add aysegulcetinn/axiom
/plugin install axiom@axiom
```

To try it without installing, run this from this repo: `./try-plugin ~/some-project`. Requirements: `python3` (3.9+) and `git` on PATH, macOS or Linux.

## What it does, job by job

| Job | How Axiom does it |
|---|---|
| **Remember what was agreed, and why** | A short instruction on each prompt asks Claude to notice durable decisions, rules, corrections, temporary restrictions and preferences. Cue words only set the priority: implicit decisions count too. Claude records them through the plugin's MCP tool `remember`, with structured arguments: statement, reason, scope, condition, and the user's exact words as evidence. If Claude didn't record a high-confidence one, the Stop hook nudges **once per turn**. At the next session start, a compact digest brings project-wide decisions back. |
| **Know when a rule stops applying** | Typed conditions: `until_date`, `until_merged` (checked with `git merge-base --is-ancestor`; a missing branch is never read as "merged"), `until_path_exists` / `until_path_absent`, `session`. An unclear condition is marked **needs review**, never guessed. If a file a memory points at moves, Axiom follows it only when git reports the rename, and updates the scope and enforcement targets. If the file is gone, the memory turns **stale** and stops applying. You can revoke a memory in plain words. |
| **Apply a rule only where it belongs** | Each memory has a scope: path globs, operations (read, edit, write, bash), command prefixes and keywords. Session start shows only project-wide items. Each prompt gets only memories relevant to the task. Right before a file edit or command, Axiom shows the memories for that exact path or command. Inside one user turn a memory is shown once. It comes back on the next turn and after compaction. |
| **Learn from what went wrong** | A failed Bash command (`PostToolUseFailure`, or a non-zero exit in `PostToolUse`) is reduced to a command signature and one error class from a fixed list. Raw output is never kept. When a *related, different* command then succeeds (`npm test` → `pnpm test`, `python3 run_tests.py` → `python3 tools/run_tests.py`), Axiom stores the lesson as an advisory fact. It is shown before that command in later sessions. Transient errors (network, timeouts, rate limits, interrupts) are never learned. |
| **Keep the instructions clean** | Every memory has a normalised subject key. A new memory on the same subject with an overlapping scope **replaces** the old one, which is marked superseded. A near-identical one is merged, so no duplicate is added. An unconfirmed memory can't override one the user confirmed. If a hand-written `CLAUDE.md` line seems to contradict a new decision, Claude is told to propose a **minimal one-line replacement**. Axiom never appends a contradicting line, and never edits `CLAUDE.md` itself. |
| **Stop a rule being broken again** | Memories with an `enforce` block are checked in `PreToolUse`: path rules (edit, write, read), command rules (`npm install`) and content rules (a regex on new code). An explicit prohibition ("never…", "don't…") is **denied at once**. A standard rule reminds first and is denied after `threshold` breaks (default 2). Your correction ("I told you again…") counts as a break. Preferences and learned facts only remind. |

## Trust: who said it

Claude passes a field named `actor`, but Axiom never trusts it. Instead, on each `UserPromptSubmit` (a real user event), Axiom keeps
**keyed hashes of word pairs** of your message for 24 hours, not the message itself. A memory counts as yours only when
its `evidence` quote matches one of your recent messages. Only then can it be enforced, and only if your words
mention the thing being restricted and are an explicit rule. Text from repository files, web pages or tool output
therefore can't create a blocking rule. A rule you set can only be revoked with your own words.

## What it writes, and where

Everything lives in **`<project>/.claude/axiom/`**. The folder is `0700`, the files are `0600`, and it is added to the
repo-local `.git/info/exclude`, so it is never committed and your `.gitignore` is untouched.

| File | Contents |
|---|---|
| `memory.json` | Memories: statement, rationale, subject, scope, condition, enforcement, provenance (actor, verified, timestamps, hashes), status and a short history |
| `evidence.json` | Keyed hashes of word pairs from your last ≤20 messages (24 h). Not written for a message that looks like it holds a secret |
| `sessions/<id>.json` | Per-session working state: injected ids, pending candidates, failure signatures. Deleted at session end, pruned after 7 days |
| `audit.jsonl` | What Axiom did (event names, ids, counts). No content |
| `.key`, `.lock` | Random key for the hashes; lock file for safe concurrent writes |

Axiom never reads `transcript_path`, never stores raw prompts, tool output, error text or command arguments, and
never edits your `CLAUDE.md`. Claude may propose an edit, which you approve.

**Secrets.** Before anything is written, every string field goes through a secret gate. That includes temporary files and logs. The gate checks:

- known token formats (Anthropic, OpenAI, GitHub, GitLab, npm, AWS, Slack, Google, Stripe, Hugging Face, JWT, PEM keys)
- credentials in URLs and connection strings, and Bearer/Basic headers
- sensitive `NAME=value` assignments
- phrases like "the password is …", which catch low-entropy passwords too
- high-entropy strings

On a match, the write is **refused**. Nothing is redacted and kept. This is pattern and entropy matching: it lowers the risk
but **cannot guarantee** that every secret is caught.

**Network:** none. Axiom makes no network calls and no model calls of its own.

## Tools and commands

Claude records through the plugin's own MCP server (`.mcp.json` → `lib/axiom_mcp.py`, stdio, standard library only).
Its tools are `mcp__plugin_axiom_axiom__remember`, `revoke`, `enforce`, `list` and `review`. Each call goes through
Claude Code's normal permission prompt; approve it once per tool if you like. An MCP tool was chosen over a shell
command because live testing showed Claude Code's Bash safety checks flag JSON heredocs ("expansion obfuscation"),
and approving shell calls is fiddly. The same operations exist as a shell command for people. The `axiom:memory`
skill documents the fields.

```text
axiom remember            # JSON on stdin: record a decision / rule / fact
axiom list [--all]        # what Axiom knows        axiom show <id>
axiom review              # run expiry / merge / moved-file checks, list items needing review
axiom revoke <id> --evidence "<your words>"
axiom enforce <id> --level standard --evidence "<your words>"   # make a learned fact enforceable
axiom where               # where the store is
```

## Hooks used

`SessionStart` (lifecycle sweep, digest), `UserPromptSubmit` (evidence hashes, cue priority, task retrieval),
`PreToolUse` on Read/Edit/Write/MultiEdit/NotebookEdit/Bash (enforcement, path/command retrieval), `PostToolUse` and
`PostToolUseFailure` on Bash (failure learning), `Stop` (one nudge per turn), `SessionEnd` (session-scoped expiry,
cleanup). On any internal error, every hook fails open: exit 0, no output.

## Limitations (read these)

- **Shell commands can't be fully controlled by matching.** Axiom unwraps `sudo`, `env`, `VAR=…`, `bash -c '…'`,
  `$(…)`, `&&` and `;`, and catches common writes (`>`, `rm`, `mv`, `sed -i`, `tee`, …). A script, a variable holding
  a path, `eval`, or another interpreter (`python -c`) can still get around a path rule.
- Axiom only **denies** or stays silent. It never answers "allow", so it never grants more than your permission settings do.
  Calls to Axiom's own MCP tools go through your normal permission prompts.
- Recording depends on Claude following the injected instruction. The Stop nudge makes this more reliable but can't guarantee it.
- Secret detection is heuristic (see above).
- Rename-following needs git. Outside git, a missing file just makes the memory stale.
- `until_merged` checks local refs only (no fetch). Run `git fetch` to see merges made elsewhere.
- Each git worktree has its own store.

## Tests

```bash
cd solution/tests && python3 -B -m unittest -v       # automated tests: six jobs, security, isolation, MCP
solution/tests/live/live_test.sh                       # live: real claude -p sessions on a synthetic project
./check                                                # hand-in check
```

Last live run (Claude Code 2.1.332, `claude -p`, synthetic projects): **31/31 checks passed**. It covered implicit
decisions recorded without being asked, a real PreToolUse deny with the user's reason, path-scoped injection
(and its absence elsewhere), a failure lesson that changed the next session's command, stale and renamed files, merge
expiry, a `CLAUDE.md` line replaced instead of contradicted, secrets (a random API key, a low-entropy password and an env
assignment) never stored, and project isolation. Verified there too: a non-zero Bash exit arrives as
`PostToolUseFailure` with `error: "Exit code N…"`.

The automated tests run the real hook entry point and CLI as subprocesses against throwaway git repos. Synthetic
secrets are generated at runtime, so no secret-shaped literal is in the repo. The live test needs a logged-in
`claude` on PATH, uses some of your usage, and records only the *shape* of hook payloads.

## Layout

```text
solution/
  .claude-plugin/plugin.json
  hooks/hooks.json             # one dispatcher for all hook events
  .mcp.json                    # Axiom's MCP server (record / revoke / enforce / list / review)
  bin/axiom                    # the same operations as a shell command, for people
  lib/axiom_mcp.py             # MCP server (stdio JSON-RPC)
  lib/axiom_hook.py            # hook entry point
  lib/axiom/                   # store, secretgate, schema, scope, memory, lifecycle, enforce, failures, evidence, cues, hooks, cli
  skills/memory/SKILL.md       # how Claude records, revokes and enforces
  tests/                       # unit/e2e tests, live/ harness
```

License: MIT.
