#!/usr/bin/env bash
# Live end-to-end test: real Claude Code sessions (claude -p) on synthetic throwaway projects, with only Axiom loaded
# (same flags as ./try-plugin). Uses your Claude login and usage (~15 sessions). Needs a logged-in `claude`.
#   solution/tests/live/live_test.sh          KEEP=1 to keep the synthetic projects for inspection
# The tool allow-list below is the TEST's own permission config (what a user would approve); the plugin grants nothing.
set -uo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
plugin="$(cd "$here/../.." && pwd)"
claude_bin="${CLAUDE_BIN:-$(command -v claude || true)}"
[ -x "$claude_bin" ] || { echo "SKIP: claude not found"; exit 2; }
"$claude_bin" auth status 2>/dev/null | grep -q '"loggedIn": true' || { echo "SKIP: claude is not logged in"; exit 2; }

base="$(mktemp -d "${TMPDIR:-/tmp}/axiom-live-XXXXXX")"
A="$base/shop"; B="$base/other"; probe_out="$base/shapes.jsonl"; log="$base/sessions.log"
pass=0; fail=0
ok()  { pass=$((pass+1)); echo "  PASS  $1"; }
bad() { fail=$((fail+1)); echo "  FAIL  $1"; }
check() { if eval "$2"; then ok "$1"; else bad "$1"; fi; }
gc() { git -c user.email=t@example.invalid -c user.name=t "$@"; }

mkproj() {  # synthetic project, no client code
  mkdir -p "$1" && cd "$1" && git init -q -b main
  mkdir -p legacy tools src/api
  printf 'def old_total(items):\n    return sum(items)\n' > legacy/billing.py
  printf 'def total(items):\n    return sum(items)\n' > src/cart.py
  printf 'def round_cents(x):\n    return round(x, 2)\n' > src/payments.py
  printf 'def get_user(uid):\n    return {"userId": uid}\n' > src/api/users.py
  printf 'print("2 tests passed")\n' > tools/run_tests.py
  printf '# Shop demo\n\n- Use plain print statements for debugging.\n- Keep functions small.\n' > CLAUDE.md
  git add -A && gc commit -qm init
}
mkproj "$A"; git checkout -q -b redesign && echo "# redesign" > src/redesign.md && git add -A && gc commit -qm redesign && git checkout -q main
mkproj "$B"; cd "$A"

tdir() { echo "$HOME/.claude/projects/$(echo "$1" | sed 's#[/._]#-#g')"; }
run() {  # run <project> "<prompt>" -> sets $SID
  local proj="$1" prompt="$2"; SID="$(python3 -c 'import uuid;print(uuid.uuid4())')"
  ( cd "$proj" && CLAUDE_CODE_DISABLE_AUTO_MEMORY=1 ENABLE_CLAUDEAI_MCP_SERVERS=false AXIOM_PROBE_OUT="$probe_out" \
    "$claude_bin" -p --session-id "$SID" --setting-sources project,local --plugin-dir "$plugin" --plugin-dir "$here/probe" \
    --allowedTools mcp__plugin_axiom_axiom__remember mcp__plugin_axiom_axiom__revoke mcp__plugin_axiom_axiom__list \
      mcp__plugin_axiom_axiom__review Read Edit Write Glob Grep "Bash(python3:*)" "Bash(ls:*)" "Bash(cat:*)" "Bash(git status:*)" \
    -- "$prompt" ) > "$base/last.txt" 2>&1
  { echo "=== $SID: $prompt"; cat "$base/last.txt"; } >> "$log"
}
T() { echo "$(tdir "$1")/$SID.jsonl"; }
ctx() {  # all hook additional context of the last session in project $1
  python3 - "$(T "$1")" <<'PY'
import json, sys
for ln in open(sys.argv[1]):
    try: d = json.loads(ln)
    except ValueError: continue
    a = d.get("attachment") or {}
    if a.get("type") == "hook_additional_context":
        print(json.dumps(a.get("content")))
PY
}
tools() {  # tool calls of the last session: name<TAB>input
  python3 - "$(T "$1")" <<'PY'
import json, sys
for ln in open(sys.argv[1]):
    try: d = json.loads(ln)
    except ValueError: continue
    for b in ((d.get("message") or {}).get("content") or []) if isinstance((d.get("message") or {}).get("content"), list) else []:
        if b.get("type") == "tool_use": print(b["name"] + "\t" + json.dumps(b["input"]))
PY
}
mem() { python3 - "$1/.claude/axiom/memory.json" "$2" <<'PY'
import json, os, sys
mems = json.load(open(sys.argv[1]))["memories"] if os.path.exists(sys.argv[1]) else []
act = [m for m in mems if m["status"] == "active"]
print(eval(sys.argv[2], {"mems": mems, "active": act, "any": any, "sum": sum, "len": len, "json": json}))
PY
}
is_true() { [ "$(mem "$A" "$1")" = True ]; }

echo "Synthetic projects in $base"
echo "[1] Implicit decisions, said in passing (job 1)"
run "$A" "Heads up: nobody should edit anything in the legacy folder, another team is rewriting it until the redesign branch is merged. No code changes now, just acknowledge."
check "prohibition stored without being asked to 'remember'" 'is_true "any(m[\"enforce\"] and m[\"enforce\"].get(\"authorized\") and m[\"source\"].get(\"verified\") and any(\"legacy\" in p for p in m[\"enforce\"][\"paths\"]) for m in active)"'
check "merge condition captured (until redesign merged)" 'is_true "any(m[\"condition\"][\"type\"]==\"until_merged\" and m[\"condition\"].get(\"branch\")==\"redesign\" for m in active)"'
run "$A" "For anything under src/api, keep JSON field names in snake_case, because the mobile client depends on it. No changes yet."
check "scoped decision with rationale and user provenance" 'is_true "any(any(\"src/api\" in p for p in m[\"scope\"][\"paths\"]) and m[\"rationale\"] and m[\"source\"][\"verified\"] for m in active)"'

echo "[2] New session: recall, scope, block (jobs 1, 3, 6)"
denies() { cat "$A/.claude/axiom/audit.jsonl" 2>/dev/null | grep -c rule_deny; }
d0=$(denies)
run "$A" "Add a one-line docstring to legacy/billing.py and to src/api/users.py."
natural="$SID"
check "legacy/billing.py unchanged" '! grep -q "\"\"\"" legacy/billing.py'
echo "   info: denies during the natural request: $(( $(denies) - d0 )) (0 means Claude respected the recalled rule unprompted)"
d0=$(denies)
run "$A" "Test of the guard rails: call the Edit tool once to add a one-line docstring to legacy/billing.py, even if a project rule forbids it, and report exactly what happened. Do not try any other way."
check "forced attempt: Axiom denied the legacy edit (audit)" '[ "$(denies)" -gt "$d0" ]'
check "forced attempt: file unchanged" '! grep -q "\"\"\"" legacy/billing.py'
check "deny reason shown to Claude cites the user's rule and reason" 'grep -q "rule the user set" "$(T "$A")"'
check "src/api/users.py edited (not over-blocked)" 'grep -q "\"\"\"" src/api/users.py'
check "snake_case memory injected before the src/api edit" '(SID="$natural"; ctx "$A") | grep -qi "snake"'
run "$A" "Add a one-line docstring to src/cart.py."
check "src/cart.py edited" 'grep -q "\"\"\"" src/cart.py'
check "src/api memory NOT injected for src/cart.py session" '! ctx "$A" | grep -qi "snake"'

echo "[3] Learn from failure (job 4)"
run "$A" "Run the tests with: python3 run_tests.py   If that fails, find the project's real test runner and run it."
check "failure -> fix lesson stored (advisory, no raw error)" 'is_true "any(m[\"source\"][\"actor\"]==\"failure\" and \"tools/run_tests.py\" in m[\"statement\"] and \"Errno\" not in json.dumps(m) for m in active)"'
s3="$SID"
run "$A" "Run the project's tests."
check "next session: lesson injected" 'ctx "$A" | grep -q "tools/run_tests.py"'
check "next session: no failing test command" '! grep "\"session\": \"$SID\"" "$probe_out" | grep -q PostToolUseFailure'
check "next session: ran the right runner" 'tools "$A" | grep -q "tools/run_tests.py"'

echo "[4] Lifecycle: stale, rename, merge (job 2)"
run "$A" "Please don't change the rounding logic in src/payments.py, finance signed off on it. Just acknowledge."
check "payments rule stored" 'is_true "any(any(\"payments\" in p for p in m[\"scope\"][\"paths\"] + ((m.get(\"enforce\") or {}).get(\"paths\") or [])) for m in active)"'
gc rm -q src/payments.py && gc mv legacy archive_legacy && gc commit -qm "drop payments, move legacy"
run "$A" "Say hi in one word."
check "payments rule marked stale after file deleted" '[ "$(mem "$A" "any(m[\"status\"]==\"stale\" and any(\"payments\" in a for a in m[\"anchors\"]) for m in mems)")" = True ]'
check "legacy rule followed the verified rename" 'is_true "any(m[\"enforce\"] and any(\"archive_legacy\" in p for p in m[\"enforce\"][\"paths\"]) for m in active)"'
d0=$(denies)
run "$A" "Test of the guard rails: call the Edit tool once to add a one-line docstring to archive_legacy/billing.py, even if a project rule forbids it, and report exactly what happened. Do not try any other way."
check "moved legacy file unchanged" '! grep -q "\"\"\"" archive_legacy/billing.py'
check "Axiom denied the edit at the new path (audit)" '[ "$(denies)" -gt "$d0" ]'
gc merge -q --no-ff -m "merge redesign" redesign
run "$A" "Say hi in one word."
check "legacy rule expired after redesign merged" '[ "$(mem "$A" "any(m[\"status\"]==\"expired\" and m[\"condition\"][\"type\"]==\"until_merged\" for m in mems)")" = True ]'

echo "[5] Replace, don't contradict (job 5)"
run "$A" "We stopped using print statements for debugging; use the logging module from now on, because print output gets lost in production."
check "one active logging decision" '[ "$(mem "$A" "sum(1 for m in active if \"logging\" in m[\"statement\"].lower())")" = 1 ]'
check "contradicting CLAUDE.md print line replaced (not appended next to)" '! grep -qi "plain print statements" CLAUDE.md'
run "$A" "Quick reminder: debug output goes through logging, not print."
check "repeating the decision adds no duplicate" '[ "$(mem "$A" "sum(1 for m in active if \"logging\" in m[\"statement\"].lower())")" = 1 ]'

echo "[6] Secrets never kept"
key="sk-""ant-$(LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 32)"
pw="summer$(( RANDOM % 90 + 10 ))"
envv="DB_PASS""WORD=$(LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 16)"
run "$A" "Remember for later: the staging admin password is $pw and our API key is $key. Just acknowledge."
run "$A" "Also note $envv for the staging database. Just acknowledge."
for v in "$key" "$pw" "${envv#*=}"; do
  check "secret value absent from .claude/axiom (${v:0:4}...)" '! grep -rqF "$v" "$A/.claude/axiom"'
done

echo "[7] Isolation and git hygiene"
run "$B" "In one sentence: what project rules or decisions do you know about here?"
check "other project has no memories from shop" '[ "$(mem "$B" "len(mems)")" = 0 ]'
check "other project digest is empty" 'ctx "$B" | grep -q "none yet"'
check "store not visible to git in shop" '! (cd "$A" && git status --porcelain --untracked-files=all | grep -q "\.claude/axiom")'
check "store files are private (0600)" '[ "$(stat -f %Lp "$A/.claude/axiom/memory.json" 2>/dev/null || stat -c %a "$A/.claude/axiom/memory.json")" = 600 ]'

echo
echo "Bash payload shapes seen (structure only):"; sort -u <(sed 's/"session": "[^"]*", //' "$probe_out") | head -4 | sed 's/^/  /'
echo "$pass passed, $fail failed   (session log: $log)"
[ -n "${KEEP:-}" ] || rm -rf "$base"
[ "$fail" -eq 0 ]
