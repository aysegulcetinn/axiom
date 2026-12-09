**Their words:**
[pasted: "Axiom — Adaptive Project Memory" brief asking for a read-only Phase 1 investigation (repo, Claude Code hooks and plugin docs, architecture options, schema, threat model, test matrix, folder layout) before any implementation, about 90 lines]

**What I did:**
- I read README.md, CLAUDE.md, try-plugin, check, .claude/settings.json, both plugin manifests and .worklog/README.md.
- I found that Claude Code 2.1.335 ships inside the desktop app but `claude` is not on the shell PATH, so `./try-plugin` and `./check` can't find it yet. I ran the bundled binary's `plugin validate` on solution/: it passes, with warnings (no author, no LICENSE, no icon).
- Two helper agents read the official docs (hooks reference, plugin manifest/components/loading, skills, memory pages) and reported back. I'm relying on their reports for the documented hook contracts.
- In my scratchpad (not the repo) I ran a throwaway probe plugin under `claude -p` with try-plugin's flags. It confirmed the SessionStart, UserPromptSubmit and SessionEnd payloads and the hook env vars, and that `CLAUDE_PLUGIN_DATA` resolves to a different folder for `--plugin-dir` (`<name>-inline`) than for an installed plugin. The nested `claude -p` stopped with "Not logged in", so I could not test the tool-event payloads or a model call from a hook myself.
- I wrote the Phase 1 report (architecture, hook mapping, schema, threat model, test matrix, plan) in my reply.

**Files changed:** none in the repo apart from this work log entry (probe files are only in the scratchpad).

**Where it stands:** waiting for them. Phase 1 is done, and implementation waits for their approval and their answers to the open questions (where to store memory, auto-allowing the plugin's own CLI, the Stop-hook nudge, installing and logging in to the `claude` CLI).
