#!/usr/bin/env python3
"""Test-only probe: append the structure of PostToolUse/PostToolUseFailure Bash payloads to $AXIOM_PROBE_OUT."""
import json, os, sys
d = json.load(sys.stdin)
out = os.environ.get("AXIOM_PROBE_OUT")
if out and d.get("tool_name") == "Bash":
    r = d.get("tool_response")
    shape = {"event": d.get("hook_event_name"), "session": d.get("session_id"),
             "response_type": type(r).__name__,
             "response_keys": sorted(r) if isinstance(r, dict) else None,
             "int_fields": {k: v for k, v in (r or {}).items() if isinstance(v, (int, bool))} if isinstance(r, dict) else None,
             "has_error_field": "error" in d, "error_starts": str(d.get("error", ""))[:12] if "error" in d else None}
    with open(out, "a") as fh:
        fh.write(json.dumps(shape) + "\n")
