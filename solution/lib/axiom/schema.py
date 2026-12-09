"""Validate and normalise memory input coming from the model (untrusted) into a stored record."""
import datetime
import os
import re
import shlex

from . import scope as sc
from .textutil import clip, content_words, subject_key, words

KINDS = ("decision", "rule", "preference", "restriction", "fact")
OPS = ("read", "edit", "write", "bash")
CONDITIONS = ("none", "until_date", "until_merged", "until_path_exists", "until_path_absent", "session", "review")
ACTIONS = ("deny_path", "deny_bash", "deny_content")
LEVELS = ("prohibition", "standard", "advisory")
_BRANCH = re.compile(r"^(?!-)(?!.*\.\.)[A-Za-z0-9._/\-]{1,100}$")
_CMD_TOKEN = re.compile(r"^[A-Za-z0-9_.:@+/=,\-]{1,40}$")
_KEYWORD = re.compile(r"^[a-z0-9][a-z0-9_.\-]{1,39}$")


class Invalid(ValueError):
    pass


def _str(value, name, limit, required=False):
    if value is None or value == "":
        if required:
            raise Invalid("%s is required" % name)
        return ""
    if not isinstance(value, str):
        raise Invalid("%s must be a string" % name)
    return clip(value, limit)


def _list(value, name, limit):
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        raise Invalid("%s must be a list" % name)
    return value[:limit]


def command_tokens(text):
    try:
        toks = shlex.split(str(text))
    except ValueError:
        raise Invalid("command is not valid shell syntax")
    if not 1 <= len(toks) <= 6 or not all(_CMD_TOKEN.match(t) for t in toks):
        raise Invalid("command must be 1-6 plain tokens like 'npm test' (no quotes, paths outside, or values)")
    return toks


def _regex(pattern):
    if not isinstance(pattern, str) or not 1 <= len(pattern) <= 120:
        raise Invalid("enforce.pattern must be a regex of 1-120 characters")
    if re.search(r"\([^)]*[+*][^)]*\)\s*[+*{]", pattern):
        raise Invalid("enforce.pattern has nested repetition; use a simpler regex")
    try:
        re.compile(pattern)
    except re.error as e:
        raise Invalid("enforce.pattern is not a valid regex: %s" % e)
    return pattern


def normalize(raw, root):
    """Return (record_fields, warnings). Raises Invalid on bad input. Never trusts provenance fields."""
    if not isinstance(raw, dict):
        raise Invalid("input must be a JSON object")
    warnings = []
    kind = raw.get("kind") or "decision"
    if kind not in KINDS:
        raise Invalid("kind must be one of %s" % ", ".join(KINDS))
    statement = _str(raw.get("statement"), "statement", 300, required=True)
    rationale = _str(raw.get("rationale"), "rationale", 300)
    subject = _str(raw.get("subject"), "subject", 80) or " ".join(content_words(statement)[:4])

    s_raw = raw.get("scope") or {}
    if not isinstance(s_raw, dict):
        raise Invalid("scope must be an object")
    paths = []
    for p in _list(s_raw.get("paths"), "scope.paths", 10):
        try:
            paths.append(sc.normalize_glob(root, p))
        except ValueError as e:
            raise Invalid("scope.paths: %s" % e)
    ops = [o for o in _list(s_raw.get("ops"), "scope.ops", 4) if o in OPS]
    keywords = []
    for k in _list(s_raw.get("keywords"), "scope.keywords", 10):
        k = str(k).lower().strip()
        if _KEYWORD.match(k):
            keywords.append(k)
    commands = [" ".join(command_tokens(c)) for c in _list(s_raw.get("commands"), "scope.commands", 5)]
    always = bool(s_raw.get("always")) or not (paths or keywords or commands)
    scope = {"paths": paths, "ops": ops, "keywords": keywords, "commands": commands, "always": always}

    condition = _condition(raw.get("condition"), root, warnings)
    enforce = _enforce(raw.get("enforce"), paths, root)

    anchors = []
    for p in list(paths) + list((enforce or {}).get("paths", [])):
        lit = sc.literal_prefix(p) if sc.has_glob(p) else p
        if lit and lit not in anchors and os.path.exists(os.path.join(root, lit)):
            anchors.append(lit)
    for p in paths + (enforce or {}).get("paths", []):
        lit = sc.literal_prefix(p) if sc.has_glob(p) else p
        if lit and not os.path.exists(os.path.join(root, lit)) and condition["type"] != "until_path_exists":
            warnings.append("path '%s' does not exist in the project yet" % lit)

    return {
        "kind": kind, "statement": statement, "rationale": rationale, "subject": subject,
        "subject_key": subject_key(subject), "scope": scope, "condition": condition, "enforce": enforce,
        "anchors": anchors[:10],
    }, warnings


def _condition(raw, root, warnings):
    if not raw:
        return {"type": "none"}
    if not isinstance(raw, dict):
        return {"type": "review", "note": clip(str(raw), 120)}
    ctype = raw.get("type") or "none"
    if ctype not in CONDITIONS:
        return {"type": "review", "note": clip("unrecognised condition: %s" % ctype, 120)}
    if ctype == "until_date":
        value = str(raw.get("value") or raw.get("date") or "")[:10]
        try:
            datetime.date.fromisoformat(value)
        except ValueError:
            return {"type": "review", "note": "date not in YYYY-MM-DD form"}
        return {"type": ctype, "value": value}
    if ctype == "until_merged":
        branch = str(raw.get("branch") or raw.get("value") or "")
        into = str(raw.get("into") or "")
        if not _BRANCH.match(branch) or (into and not _BRANCH.match(into)):
            return {"type": "review", "note": "branch name missing or invalid"}
        return {"type": ctype, "branch": branch, "into": into}
    if ctype in ("until_path_exists", "until_path_absent"):
        try:
            return {"type": ctype, "value": sc.normalize_glob(root, raw.get("value") or raw.get("path"))}
        except ValueError as e:
            return {"type": "review", "note": clip("bad path: %s" % e, 120)}
    if ctype == "review":
        return {"type": "review", "note": clip(raw.get("note") or raw.get("value") or "", 120)}
    return {"type": ctype}


def _enforce(raw, scope_paths, root):
    if not raw:
        return None
    if not isinstance(raw, dict):
        raise Invalid("enforce must be an object")
    action = raw.get("action")
    if action not in ACTIONS:
        raise Invalid("enforce.action must be one of %s" % ", ".join(ACTIONS))
    level = raw.get("level") or "standard"
    if level not in LEVELS:
        raise Invalid("enforce.level must be one of %s" % ", ".join(LEVELS))
    try:
        threshold = int(raw.get("threshold") or 2)
    except (TypeError, ValueError):
        threshold = 2
    out = {"action": action, "level": level, "threshold": max(1, min(threshold, 5)), "violations": 0}
    paths = []
    for p in _list(raw.get("paths"), "enforce.paths", 10) or scope_paths:
        try:
            paths.append(sc.normalize_glob(root, p))
        except ValueError as e:
            raise Invalid("enforce.paths: %s" % e)
    if action == "deny_path":
        if not paths:
            raise Invalid("deny_path needs enforce.paths or scope.paths")
        ops = [o for o in _list(raw.get("ops"), "enforce.ops", 3) if o in ("read", "edit", "write")]
        out.update(paths=paths, ops=ops or ["edit", "write"])
    elif action == "deny_bash":
        out["command"] = " ".join(command_tokens(raw.get("command") or raw.get("pattern") or ""))
    else:
        out.update(pattern=_regex(raw.get("pattern")), paths=paths)
    return out


def binding_terms(enforce):
    """Words the user's own quote must contain for this enforcement to count as user-authorised."""
    if enforce["action"] == "deny_bash":
        return [w for w in words(enforce["command"]) if not w.startswith("-")][:2]
    if enforce["action"] == "deny_path":
        terms = []
        for p in enforce["paths"]:
            segs = [s for s in re.split(r"[/*?\[\]{}.]+", sc.literal_prefix(p) or p) if len(s) > 1]
            if segs:
                terms.append(segs[-1].lower())
        return terms[:1]
    return [w for w in re.findall(r"[A-Za-z_]{3,}", enforce["pattern"])][:1]
