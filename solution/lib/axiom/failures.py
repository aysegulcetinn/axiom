"""Failure-driven learning from structured, sanitised evidence only (command heads and an error class).

Nothing of the raw error output or command arguments is stored: just a short command signature made of plain
tokens and one class name from a fixed list. Transient errors (network, timeouts, rate limits, interrupts) are
never learned. A lesson is only kept when a failed command is followed by a different, related command that works.
"""
import posixpath
import re

from . import scope as sc

TRANSIENT = re.compile(
    r"timed? ?out|\b(?:ETIMEDOUT|ECONNRESET|ECONNREFUSED|EAI_AGAIN|ENOTFOUND)\b|could not resolve host|network is unreachable|"
    r"rate.?limit|\b429\b|\b50[234]\b|temporar(?:y|ily)|try again|interrupted|\bkilled\b|SIGTERM|SIGINT|"
    r"connection (?:reset|refused)|socket hang up|lock file.*exists|resource busy", re.I)
CLASSES = [
    ("command_not_found", r"command not found|not recognized as an internal|executable file not found|: not found\b|spawn \S+ ENOENT"),
    ("wrong_tool", r"unsupported engine|this project is configured to use|use \S+ instead|only allows|packagemanager|"
                   r"please use \S+|must be run with|requires? \S+ to be used"),
    ("missing_dependency", r"modulenotfounderror|no module named|cannot find module|could not resolve dependenc|"
                           r"missing script|unresolved import|package \S+ (?:is )?not (?:found|installed)"),
    ("permission", r"permission denied|EACCES|EPERM|operation not permitted"),
    ("usage", r"unknown (?:option|command|flag|argument)|invalid (?:option|argument)|unrecognized|usage:|did you mean"),
    ("missing_file", r"no such file or directory|ENOENT|cannot open|can't open"),
    ("test_failure", r"\bFAIL(?:ED)?\b|assertionerror|tests? failed|\bfailing\b"),
    ("build_error", r"error TS\d+|syntaxerror|compilation (?:failed|error)|error\[E\d+\]"),
]
_COMPILED = [(n, re.compile(p, re.I)) for n, p in CLASSES]
LEARNABLE = {"command_not_found", "wrong_tool", "missing_dependency", "usage", "missing_file", "permission", "error"}
_TRIVIAL = {"run", "exec", "x", "sudo", "-m", "python", "python3", "node", "sh", "bash", "-c", "--", "uv", "poetry", "npx", "pipenv", "bundle"}
WINDOW = 8


def classify(text):
    text = text or ""
    if TRANSIENT.search(text):
        return "transient"
    for name, rx in _COMPILED:
        if rx.search(text):
            return name
    return "error"


def bash_outcome(tool_response):
    """(failed, text) from a PostToolUse Bash response. failed is True/False, or None when unknown."""
    r = tool_response
    if isinstance(r, str):
        failed = bool(re.match(r"(?is)^\s*(?:error|exit code [1-9]|command failed)", r))
        return failed, r[-4000:]
    if isinstance(r, dict):
        text = "%s\n%s" % (r.get("stderr") or "", r.get("stdout") or "")
        if r.get("interrupted"):
            return None, text
        for key in ("exitCode", "exit_code", "returncode", "returnCode", "code"):
            if isinstance(r.get(key), int):
                return r[key] != 0, text
        if r.get("is_error") or r.get("isError"):
            return True, text
        return False, text
    return None, ""


def signature(command):
    """Signature of the main command of a shell line (the first simple command that is not cd/export)."""
    for toks in sc.split_commands(command):
        if toks and toks[0] not in ("cd", "export", "source", ".", "set", "echo", "true"):
            return sc.command_signature(toks, limit=5)
    return ""


def _core(sig):
    return [posixpath.basename(t) or t for t in sig.split() if t not in _TRIVIAL and not t.startswith("-")]


def related(fail_sig, ok_sig):
    """Is the successful command plausibly the fix for the failed one?

    Different program, same task (npm test -> pnpm test), or same program with the failed task kept
    (npm test -> npm run test). Same program doing something else (npm test -> npm run lint) is not a fix.
    """
    if fail_sig == ok_sig:
        return False
    a, b = _core(fail_sig), _core(ok_sig)
    if not a or not b:
        return False
    if a[0] != b[0]:
        return bool(set(a[1:]) & set(b)) or a[0] in b[1:]
    return set(a[1:]) <= set(b[1:])


def lesson(fail, ok_sig):
    """Memory fields for a verified failure -> fix pair."""
    fail_sig = fail["sig"]
    head = fail_sig.split()[0]
    return {
        "kind": "fact",
        "subject": "command %s" % fail_sig,
        "statement": "In this project `%s` fails (%s); `%s` works instead." % (fail_sig, fail["cls"].replace("_", " "), ok_sig),
        "rationale": "Seen failing, then the related command succeeded in the same session.",
        "scope": {"paths": [], "ops": ["bash"], "keywords": [w for w in {head, ok_sig.split()[0]} if re.match(r"^[a-z0-9][a-z0-9_.\-]{1,39}$", w)],
                  "commands": [fail_sig], "always": False},
    }
