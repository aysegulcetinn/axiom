#!/usr/bin/env python3
"""Axiom MCP server (stdio, newline-delimited JSON-RPC, standard library only).

Gives Claude structured `remember` / `revoke` / `enforce` / `list` / `review` tools, so recording a memory needs
no shell quoting. Each call still goes through Claude Code's normal permission prompts. Every call runs through
the same validation, secret gate and provenance checks as the `axiom` CLI.
"""
import argparse
import contextlib
import io
import json
import os
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from axiom import cli  # noqa: E402

_OBJ = {"type": "object"}
TOOLS = [
    {"name": "remember",
     "description": ("Record a durable project memory: a decision, rule, preference, temporary restriction or fact the "
                     "user stated or implied, with their reason. Put the user's exact words in 'evidence' (required for "
                     "it to count as the user's and to be enforceable). Never include secrets."),
     "inputSchema": {"type": "object", "required": ["statement"], "properties": {
         "kind": {"type": "string", "enum": ["decision", "rule", "preference", "restriction", "fact"]},
         "subject": {"type": "string", "description": "2-4 word topic; same subject + overlapping scope replaces the old memory"},
         "statement": {"type": "string", "description": "one line"},
         "rationale": {"type": "string", "description": "the user's reason, if given"},
         "evidence": {"type": "string", "description": "the user's exact words from their message"},
         "scope": {"type": "object", "description": "where it applies; omit for project-wide", "properties": {
             "paths": {"type": "array", "items": {"type": "string"}, "description": "globs inside the project, e.g. legacy/**"},
             "ops": {"type": "array", "items": {"type": "string", "enum": ["read", "edit", "write", "bash"]}},
             "keywords": {"type": "array", "items": {"type": "string"}},
             "commands": {"type": "array", "items": {"type": "string"}, "description": "command prefixes, e.g. npm test"}}},
         "condition": {"type": "object", "description": "when it stops applying", "properties": {
             "type": {"type": "string", "enum": ["until_date", "until_merged", "until_path_exists", "until_path_absent", "session", "review"]},
             "value": {"type": "string", "description": "YYYY-MM-DD for until_date, a path for until_path_*"},
             "branch": {"type": "string"}, "into": {"type": "string"}, "note": {"type": "string"}}},
         "enforce": {"type": "object", "description": "only for a mechanically checkable rule", "properties": {
             "action": {"type": "string", "enum": ["deny_path", "deny_bash", "deny_content"]},
             "level": {"type": "string", "enum": ["prohibition", "standard", "advisory"],
                       "description": "prohibition only for an explicit never/don't"},
             "paths": {"type": "array", "items": {"type": "string"}},
             "ops": {"type": "array", "items": {"type": "string", "enum": ["read", "edit", "write"]}},
             "command": {"type": "string"}, "pattern": {"type": "string"}, "threshold": {"type": "integer"}}},
         "supersedes": {"type": "array", "items": {"type": "string"}}}}},
    {"name": "revoke", "description": "Retire a memory the user no longer wants. A rule the user set needs their own words as evidence.",
     "inputSchema": {"type": "object", "required": ["id"], "properties": {"id": {"type": "string"}, "evidence": {"type": "string"}}}},
    {"name": "enforce", "description": "Make an existing memory's rule enforceable, when the user asks for it (needs their words).",
     "inputSchema": {"type": "object", "required": ["id", "evidence"], "properties": {
         "id": {"type": "string"}, "evidence": {"type": "string"},
         "level": {"type": "string", "enum": ["prohibition", "standard"]}}}},
    {"name": "list", "description": "List this project's memories.",
     "inputSchema": {"type": "object", "properties": {"all": {"type": "boolean"}}}},
    {"name": "review", "description": "Run expiry / merged-branch / moved-file checks and list memories needing review.",
     "inputSchema": {"type": "object", "properties": {}}},
]


def call(name, args):
    args = args if isinstance(args, dict) else {}
    ns = argparse.Namespace
    if name == "remember":
        fn, a = cli.cmd_remember, ns(json=json.dumps(args), evidence=None)
    elif name == "revoke":
        fn, a = cli.cmd_revoke, ns(id=str(args.get("id", "")), evidence=args.get("evidence"))
    elif name == "enforce":
        fn, a = cli.cmd_enforce, ns(id=str(args.get("id", "")), evidence=args.get("evidence"),
                                    level=args.get("level") or "standard")
    elif name == "list":
        fn, a = cli.cmd_list, ns(all=bool(args.get("all")))
    elif name == "review":
        fn, a = cli.cmd_review, ns()
    else:
        return "unknown tool %s" % name, True
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            code = fn(a)
        except (cli.SecretRejected,) as e:
            print("NOT SAVED: %s. Nothing was written. Do not store credentials in memory." % e)
            code = 2
        except cli.schema.Invalid as e:
            print("NOT SAVED: %s" % e)
            code = 2
        except Exception as e:  # never leak data in errors
            print("axiom internal error (%s)" % type(e).__name__)
            code = 1
    return buf.getvalue().strip() or "ok", code not in (0, None)


def handle(msg):
    method, mid = msg.get("method"), msg.get("id")
    if method == "initialize":
        version = (msg.get("params") or {}).get("protocolVersion") or "2025-06-18"
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": version, "capabilities": {"tools": {}},
            "serverInfo": {"name": "axiom", "version": "0.1.0"}}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        p = msg.get("params") or {}
        text, is_error = call(p.get("name"), p.get("arguments"))
        return {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": text}], "isError": is_error}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if mid is None:  # notification
        return None
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found"}}


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        out = handle(msg) if isinstance(msg, dict) else None
        if out is not None:
            sys.stdout.write(json.dumps(out) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
