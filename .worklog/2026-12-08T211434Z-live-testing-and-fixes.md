**Their words:**
[pasted: "Claude Code CLI is now installed, available in PATH, and authenticated. Proceed immediately with live integration testing." with 10 mandatory tasks, constraints and the required final report format, about 45 lines]

**What I did:**
- I confirmed `claude` 2.1.332 is on PATH and logged in.
- I ran the original live test. It got 4/10: Claude Code's Bash safety checks refused the JSON heredoc (`axiom remember <<'JSON'`) as "expansion obfuscation", and the absolute-path call needed approval, so nothing was recorded. It also confirmed live that a non-zero Bash exit arrives as PostToolUseFailure with `error: "Exit code N…"`.
- I moved recording to a plugin MCP server (`solution/.mcp.json`, `lib/axiom_mcp.py`, standard library only, still behind normal permission prompts). I pointed the hook instructions, Stop nudge, skill and README at its tools, and added MCP unit tests.
- I rewrote `live_test.sh` to cover all six jobs, implicit decisions, secrets (a random API key, a low-entropy password, an env assignment), isolation and git hygiene, using real `claude -p` sessions on synthetic projects.
- Live run 1: 26/29. The defect: "nobody should edit…" was not read as a prohibition, so the rule stayed advisory. I fixed the cue patterns and added a regression unit test.
- I tightened the blocking checks so they need a real deny in the audit log, not just an unchanged file. Run 2 showed Claude respected the recalled rule and never tried the edit, so I added an explicit "attempt the edit" step to exercise the deny.
- Run 3: 30/31, due to my own script checking the wrong session's transcript; I fixed it. Run 4: 31/31.
- I ran 56 unit tests (pass), `claude plugin validate solution` (pass) and `./check` (no FAIL; 1 WARN for the uncommitted work log).
- I did not commit or push.

**Files changed:** solution/.mcp.json (new), solution/lib/axiom_mcp.py (new), solution/lib/axiom/hooks.py, solution/lib/axiom/cues.py, solution/hooks/hooks.json, solution/skills/memory/SKILL.md, solution/tests/test_jobs.py, solution/tests/test_mcp.py (new), solution/tests/live/live_test.sh, solution/tests/live/probe/shape.py, README.md

**Where it stands:** done for this round. All live checks pass. Not tested live: standard-rule escalation (unit-tested only), date expiry (unit-tested only), and the Stop nudge (Claude recorded every time without it). Committing waits for their approval.
