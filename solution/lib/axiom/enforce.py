"""Deterministic rule matching for PreToolUse, and the reminder -> block escalation ladder.

Axiom only ever denies or stays silent: it never answers 'allow', so it never grants a permission the user's
own configuration would not. Shell commands are matched best-effort: path matching cannot fully control
arbitrary shell execution (variables, scripts, eval, other interpreters can bypass it).
"""
import re

from . import scope as sc

FILE_TOOLS = {"Read": "read", "Edit": "edit", "MultiEdit": "edit", "NotebookEdit": "edit", "Write": "write"}
MAX_CONTENT = 200000


def tool_op(tool):
    return "bash" if tool == "Bash" else FILE_TOOLS.get(tool)


def tool_file(tool_input):
    return tool_input.get("file_path") or tool_input.get("notebook_path") or tool_input.get("path")


def _op_ok(op, ops):
    change = {"edit", "write"}
    return op in ops or (op in change and bool(change & set(ops)))


def _contents(tool, tool_input):
    if tool == "Write":
        return [tool_input.get("content") or ""]
    if tool == "Edit":
        return [tool_input.get("new_string") or ""]
    if tool == "MultiEdit":
        return [e.get("new_string") or "" for e in tool_input.get("edits") or [] if isinstance(e, dict)]
    if tool == "NotebookEdit":
        return [tool_input.get("new_source") or ""]
    return []


def matches(m, tool, tool_input, root, cwd):
    """Return a short description of how this tool call breaks memory m's rule, or None."""
    e = m.get("enforce")
    if not e or m.get("status") != "active":
        return None
    op = tool_op(tool)
    if e["action"] == "deny_path":
        if op in ("read", "edit", "write"):
            rels = sc.target_paths(root, cwd, tool_file(tool_input))
            if _op_ok(op, e["ops"]) and any(sc.match_path(p, r) for p in e["paths"] for r in rels):
                return "%s %s" % (op, rels[0])
        elif op == "bash":
            for bop, token in sc.bash_path_targets(tool_input.get("command")):
                if not _op_ok(bop if bop == "read" else "edit", e["ops"]):
                    continue
                rels = sc.target_paths(root, cwd, token)
                if any(sc.match_path(p, r) for p in e["paths"] for r in rels):
                    return "shell %s %s" % (bop, rels[0])
    elif e["action"] == "deny_bash" and op == "bash":
        want = e["command"].split()
        for toks in sc.split_commands(tool_input.get("command")):
            if sc.command_matches(want, toks):
                return "runs `%s`" % e["command"]
    elif e["action"] == "deny_content" and op in ("edit", "write"):
        rels = sc.target_paths(root, cwd, tool_file(tool_input))
        if e.get("paths") and not any(sc.match_path(p, r) for p in e["paths"] for r in rels):
            return None
        rx = re.compile(e["pattern"])
        for text in _contents(tool, tool_input):
            if isinstance(text, str) and rx.search(text[:MAX_CONTENT]):
                return "adds content matching /%s/" % e["pattern"]
    return None


def effective_level(m):
    e = m.get("enforce") or {}
    return e.get("level") if e.get("authorized") else "advisory"


def decide(m):
    """Apply the ladder to a matched memory (mutates its violation count). Returns 'deny' or 'remind'."""
    e = m["enforce"]
    level = effective_level(m)
    e["violations"] = int(e.get("violations") or 0) + 1
    if level == "prohibition":
        return "deny"
    if level == "standard" and e["violations"] >= e.get("threshold", 2):
        return "deny"
    return "remind"
