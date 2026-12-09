---
name: memory
description: Record, review, revoke or enforce project memories with the axiom MCP tools (mcp__plugin_axiom_axiom__remember, revoke, enforce, list, review). Use when the user states a durable project decision, rule, correction, temporary restriction or preference, asks what was agreed, wants a rule lifted, or asks where Axiom keeps its memory.
---

# Axiom project memory

Axiom keeps decisions for this project in `.claude/axiom/memory.json` (kept out of git). Its hooks bring the right
memory back at session start, when a request is about it, and right before a matching file edit or command. They
also block rules the user made enforceable.

## Record what the user decided

Only record things that will still matter in a later session. Skip details that are only about the current task. Never put
credentials, tokens, `.env` values or personal data in a memory: Axiom refuses them, and nothing is written.

Call the `remember` tool of the axiom MCP server (`mcp__plugin_axiom_axiom__remember`) with structured arguments, e.g.:

```json
{"kind": "decision",
 "subject": "date library",
 "statement": "Use date-fns, not moment, for new date code.",
 "rationale": "moment bloats the bundle",
 "evidence": "use date-fns instead of moment, it bloats the bundle",
 "scope": {"keywords": ["date", "moment"], "paths": ["src/**"]}}
```

Fields (only `statement` is required):

- `kind`: `decision`, `rule`, `preference`, `restriction` or `fact`.
- `subject`: a 2-4 word topic. A new memory with the same subject and an overlapping scope **replaces** the old one.
- `statement` (one line) and `rationale` (the user's reason).
- `evidence`: the user's **exact words** from a recent message. Axiom checks them against its own record of what
  the user typed. A memory without matching user words is kept as unconfirmed and advisory only.
- `scope`:
  - `paths` (globs inside the project), `ops` (`read`, `edit`, `write`, `bash`), `keywords`, `commands` (like `npm test`).
  - No scope means the memory applies project-wide and is shown at every session start.
- `condition`: when the memory stops applying.
  - `{"type": "until_date", "value": "2026-12-31"}`
  - `{"type": "until_merged", "branch": "redesign", "into": "main"}`
  - `{"type": "until_path_exists", "value": "src/new-api"}` or `until_path_absent`
  - `{"type": "session"}`
  - `{"type": "review", "note": "..."}` when the end is unclear. Don't guess.
- `enforce`: only for a rule a machine can check.
  - Actions: `{"action": "deny_path", "paths": ["legacy/**"], "ops": ["edit", "write"]}`, `{"action": "deny_bash", "command": "npm install"}`, or `{"action": "deny_content", "pattern": "console\\.log", "paths": ["src/**"]}`.
  - `level`:
    - `prohibition` blocks at once. Use it only for an explicit "never" or "don't".
    - `standard` reminds first, then blocks once broken `threshold` times (default 2).
    - `advisory` only ever reminds.
  - Enforcement turns on only when the evidence is the user's own words and mentions the thing being restricted.

The output says whether the memory was saved, a duplicate, replaced an older one, or conflicts with a memory the user
confirmed. If it lists hand-written `CLAUDE.md` lines that may say the opposite, propose a minimal one-line replacement
to the user with Edit. Don't append a contradicting line, and don't touch anything else in the file.

## Other tools

The same MCP server has `revoke` (id, evidence), `enforce` (id, level, evidence), `list` and `review`.
For people, the same operations exist as a shell command in the plugin's `bin/`:

- `axiom list` (`--all` for closed ones) and `axiom show <id>`
- `axiom review`: run expiry, merged-branch and moved-file checks, and list memories that need a person.
- `axiom revoke <id> --evidence "<user's words>"`: lift a rule when the user asks. A rule the user set can only be
  revoked with their own words.
- `axiom enforce <id> --level standard --evidence "<user's words>"`: make a learned fact or advisory rule
  enforceable, once the user asks for that.
- `axiom where`: show where memory is stored.

