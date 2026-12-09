"""Claude Code hook entry point. Reads the event JSON on stdin, prints at most one JSON answer on stdout.

Fails open: any internal error ends with exit 0 and no output, so Axiom never breaks a session.
"""
import json
import os
import sys
import time

from . import cues, enforce, evidence, failures, lifecycle, memory, schema
from . import scope as sc
from .secretgate import SecretRejected, scan_text
from .store import Store, find_root, safe_name
from .textutil import for_context, now_iso

PLUGIN_ROOT = os.environ.get("CLAUDE_PLUGIN_ROOT") or os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
CLI = os.path.join(PLUGIN_ROOT, "bin", "axiom")
SESSION_TTL = 7 * 24 * 3600


TOOL = "mcp__plugin_axiom_axiom__remember"


def cli_hint():
    return "the `remember` tool of the axiom MCP server (%s)" % TOOL


PROTOCOL = (
    "Axiom memory: if the user's message states or implies a durable project decision, rule, correction, "
    "temporary restriction or preference (and its reason), record it with %s before you finish, putting the "
    "user's exact words in `evidence`; skip one-off task details. Never record secrets.")

TEMPLATE = (
    "Axiom: this message may contain a durable project rule or decision (cues: %s). If it does, record it with "
    "%s. Fields: kind (rule|decision|preference|restriction|fact), subject (2-4 word topic), statement (one line), "
    "rationale (the user's reason), evidence (the user's exact words), scope {paths:[\"dir/**\"], keywords, ops, "
    "commands}, condition {type: until_date (value YYYY-MM-DD) | until_merged (branch, into) | until_path_exists | "
    "until_path_absent (value path) | session | review (note) }, enforce {action: deny_path (paths, ops) | deny_bash "
    "(command) | deny_content (pattern, paths); level: prohibition (explicit never/don't only) | standard | advisory}. "
    "Omit what doesn't apply. If the user lifted an earlier rule, use the axiom `revoke` tool with their words.")


# ---- session state ---------------------------------------------------------------------------------------
def _session_file(sid):
    return os.path.join("sessions", safe_name(sid) + ".json")


def load_session(store, sid):
    st = store.read_json(_session_file(sid), None)
    if not isinstance(st, dict):
        st = {"epoch": 0, "prompt_id": "", "seq": 0, "candidates": {}, "injected": {}, "failures": []}
    return st


def save_session(store, sid, st):
    st["updated"] = int(time.time())
    st["candidates"] = dict(list(st.get("candidates", {}).items())[-10:])
    st["failures"] = st.get("failures", [])[-10:]
    store.write_json(_session_file(sid), st)


def prune_sessions(store):
    d = os.path.join(store.dir, "sessions")
    try:
        for name in os.listdir(d):
            p = os.path.join(d, name)
            if time.time() - os.path.getmtime(p) > SESSION_TTL:
                os.unlink(p)
    except OSError:
        pass


# ---- output ----------------------------------------------------------------------------------------------
def context(event, text):
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text[:9500]}}


# ---- handlers --------------------------------------------------------------------------------------------
def on_session_start(store, data):
    sid = data.get("session_id", "")
    source = data.get("source", "startup")
    with store.lock():
        doc = memory.load(store)
        changes = lifecycle.sweep(store.root, doc["memories"], session_hash=evidence._short_hash(store, sid))
        memory.save(store, doc)
        st = load_session(store, sid)
        st["epoch"] = int(st.get("epoch", 0)) + (1 if source in ("compact", "clear", "resume") else 0)
        save_session(store, sid, st)
        for mid, change in changes:
            store.audit("lifecycle", id=mid, change=change.split(":")[0].replace(" ", "_"))
    prune_sessions(store)
    lines, scoped, review = memory.digest(doc)
    out = ["Axiom project memory (%s). Decisions recorded in earlier sessions with this user:" %
           ("store: .claude/axiom/memory.json")]
    out += lines or ["- (none yet)"]
    if scoped:
        out.append("%d more memories are scoped to specific files, commands or tasks; Axiom shows them when they apply." % scoped)
    for mid, change in changes[:5]:
        out.append("Lifecycle: %s %s." % (mid, for_context(change, 120)))
    if review:
        out.append("Needs review (not applied): " + "; ".join(
            "[%s] %s (%s)" % (m["id"], for_context(m["statement"], 80), m["status"]) for m in review[:4]) +
            ". Ask the user whether to keep, update or revoke these when relevant.")
    out.append(PROTOCOL % cli_hint())
    return context("SessionStart", "\n".join(out)[:3000])


def on_prompt(store, data):
    sid, pid = data.get("session_id", ""), data.get("prompt_id") or "p%d" % int(time.time())
    prompt = data.get("prompt") or ""
    notes = []
    with store.lock():
        gated = not evidence.record_prompt(store, sid, pid, prompt)
        st = load_session(store, sid)
        st["prompt_id"], st["seq"] = pid, 0
        kinds = cues.detect(prompt)
        if cues.strength(kinds) == "high" and not gated:
            st["candidates"][pid] = {"kinds": kinds[:6], "resolved": False, "intervened": False, "at": int(time.time())}
        doc = memory.load(store)
        picked, lines = memory.for_prompt(doc, prompt)
        if "correction" in kinds:  # the user says a rule was broken again: count it
            for m in picked:
                if m.get("enforce") and enforce.effective_level(m) == "standard":
                    m["enforce"]["violations"] = int(m["enforce"].get("violations") or 0) + 1
                    store.audit("violation_reported", id=m["id"])
        for m in picked:
            m["hits"] = int(m.get("hits") or 0) + 1
            st["injected"][m["id"]] = [pid, st.get("epoch", 0)]
        memory.save(store, doc)
        save_session(store, sid, st)
    if gated:
        notes.append("Axiom: this message looks like it contains a credential, so Axiom stored nothing from it. "
                     "Do not put that value in any memory, file or command output you keep.")
    if lines:
        notes.append("Axiom memories relevant to this request:\n" + "\n".join(lines))
    if not gated and cues.strength(kinds) == "high":
        notes.append(TEMPLATE % (", ".join(kinds[:4]), TOOL))
    elif not gated:
        notes.append(PROTOCOL % cli_hint())
    return context("UserPromptSubmit", "\n\n".join(notes)[:4000])


def on_pre_tool(store, data):
    if not store.exists():
        return None
    tool, ti = data.get("tool_name", ""), data.get("tool_input") or {}
    cwd = data.get("cwd") or store.root
    sid = data.get("session_id", "")
    op = enforce.tool_op(tool)
    if not op:
        return None
    with store.lock():
        doc = memory.load(store)
        denied, reminders = [], []
        for m in doc["memories"]:
            how = enforce.matches(m, tool, ti, store.root, cwd)
            if how:
                verdict = enforce.decide(m)
                store.audit("rule_" + verdict, id=m["id"], violations=m["enforce"]["violations"])
                (denied if verdict == "deny" else reminders).append((m, how))
        rels = sc.target_paths(store.root, cwd, enforce.tool_file(ti)) if op != "bash" else []
        cmds = sc.split_commands(ti.get("command")) if op == "bash" else []
        if op == "bash":
            rels = [r for _, tok in sc.bash_path_targets(ti.get("command"))
                    for r in sc.target_paths(store.root, cwd, tok)][:10]
        picked, _ = memory.for_tool(doc, op, rels, cmds)
        st = load_session(store, sid)
        key = [st.get("prompt_id", ""), st.get("epoch", 0)]
        fresh = [m for m in picked if st["injected"].get(m["id"]) != key and m not in [d for d, _ in denied + reminders]]
        for m in fresh:
            st["injected"][m["id"]] = key
        if denied or reminders or fresh:
            memory.save(store, doc)
            save_session(store, sid, st)
    if denied:
        m, how = denied[0]
        e = m["enforce"]
        why = ("Axiom blocked this call (%s): it breaks a rule the user set on %s: \"%s\"%s. %s"
               "Do not try to get around it with another tool or command. If the user wants it lifted, ask them; "
               "then use the axiom revoke tool on %s with their words as evidence.") % (
            how, (m.get("created_at") or "")[:10], for_context(m["statement"], 200),
            (" (why: %s)" % for_context(m["rationale"], 160)) if m.get("rationale") else "",
            ("This rule has now been broken %d times. " % e["violations"]) if e["level"] == "standard" else "",
            m["id"])
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": why}}
    notes = []
    for m, how in reminders:
        e = m["enforce"]
        left = e.get("threshold", 2) - e["violations"]
        tail = (" Next time this will be blocked." if enforce.effective_level(m) == "standard" and left <= 1 else "")
        notes.append("Axiom rule reminder: this call (%s) goes against %s%s Reconsider before going on." % (
            how, memory.line(m).lstrip("- "), tail))
    if fresh:
        notes.append("Axiom memories for this %s:\n%s" % ("command" if op == "bash" else "file",
                                                           "\n".join(memory.line(m) for m in fresh)))
    return context("PreToolUse", "\n".join(notes)[:3000]) if notes else None


def _is_axiom_call(command):
    for toks in sc.split_commands(command or ""):
        if toks and os.path.basename(toks[0]) == "axiom" and len(toks) > 1 and \
                toks[1] in ("remember", "revoke", "dismiss", "enforce", "learn"):
            return True
    return False


def on_post_tool(store, data, failed_event=False):
    if not store.exists():
        return None
    if (data.get("tool_name") or "").startswith("mcp__plugin_axiom_axiom__") and not failed_event:
        with store.lock():
            st = load_session(store, data.get("session_id", ""))
            for c in st["candidates"].values():
                c["resolved"] = True
            save_session(store, data.get("session_id", ""), st)
        return None
    if data.get("tool_name") != "Bash":
        return None
    sid = data.get("session_id", "")
    command = (data.get("tool_input") or {}).get("command") or ""
    if failed_event:
        failed, text = True, str(data.get("error") or "")
        if data.get("is_interrupt"):
            return None
    else:
        failed, text = failures.bash_outcome(data.get("tool_response"))
    if failed is None:
        return None
    sig = failures.signature(command)
    note = None
    with store.lock():
        st = load_session(store, sid)
        st["seq"] = int(st.get("seq", 0)) + 1
        if _is_axiom_call(command) and not failed:
            for c in st["candidates"].values():
                c["resolved"] = True
        elif failed and sig and not scan_text(sig):
            cls = failures.classify(text)
            if cls in failures.LEARNABLE:
                st["failures"].append({"sig": sig, "cls": cls, "seq": st["seq"], "done": False})
                store.audit("failure_seen", cls=cls)
        elif not failed and sig and not scan_text(sig):
            for f in reversed(st["failures"]):
                if not f["done"] and st["seq"] - f["seq"] <= failures.WINDOW and failures.related(f["sig"], sig):
                    f["done"] = True
                    try:
                        fields, _ = schema.normalize(failures.lesson(f, sig), store.root)
                        doc = memory.load(store)
                        result, rec, _ = memory.add(doc, fields, {"actor": "failure", "verified": False,
                                                                  "at": now_iso()}, note="failure then fix")
                        memory.save(store, doc)
                        store.audit("learned_" + result, id=rec["id"], cls=f["cls"])
                        note = ("Axiom learned from this session (%s): %s It is advisory; if the user confirms it is "
                                "how the project works, refine it with the axiom remember tool." % (rec["id"], rec["statement"]))
                    except (schema.Invalid, SecretRejected):
                        pass
                    break
        save_session(store, sid, st)
    return context("PostToolUseFailure" if failed_event else "PostToolUse", note) if note else None


def on_stop(store, data):
    if not store.exists() or data.get("stop_hook_active"):
        return None
    sid = data.get("session_id", "")
    with store.lock():
        st = load_session(store, sid)
        c = st["candidates"].get(st.get("prompt_id", ""))
        if not c or c.get("resolved") or c.get("intervened"):
            return None
        c["intervened"] = True  # at most one intervention per user turn
        save_session(store, sid, st)
    return {"decision": "block", "reason": (
        "Axiom: the user's last message looked like a durable project decision or rule (cues: %s) and nothing was "
        "recorded. If it is one, record it now with the axiom remember tool (the user's exact words as evidence); "
        "if it was only about this task, just finish your reply." % ", ".join(c.get("kinds", [])[:4]))}


def on_session_end(store, data):
    if not store.exists():
        return None
    with store.lock():
        doc = memory.load(store)
        changes = lifecycle.sweep(store.root, [m for m in doc["memories"]
                                               if (m.get("condition") or {}).get("type") == "session"], ending=True)
        if changes:
            memory.save(store, doc)
        store.remove(_session_file(data.get("session_id", "")))
    return None


HANDLERS = {
    "SessionStart": on_session_start,
    "UserPromptSubmit": on_prompt,
    "PreToolUse": on_pre_tool,
    "PostToolUse": lambda s, d: on_post_tool(s, d, False),
    "PostToolUseFailure": lambda s, d: on_post_tool(s, d, True),
    "Stop": on_stop,
    "SessionEnd": on_session_end,
}


def main():
    try:
        data = json.loads(sys.stdin.read() or "{}")
        handler = HANDLERS.get(data.get("hook_event_name", ""))
        if not handler:
            return 0
        root = find_root(os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd"))
        store = Store(root)
        if data.get("hook_event_name") in ("SessionStart", "UserPromptSubmit"):
            store.ensure()
        out = handler(store, data)
        if out:
            sys.stdout.write(json.dumps(out))
    except Exception as exc:  # fail open, and never echo data
        if os.environ.get("AXIOM_DEBUG"):
            raise
        sys.stderr.write("axiom: internal error (%s)\n" % type(exc).__name__)
    return 0
