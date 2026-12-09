"""Path globs, path normalisation inside the project boundary, and best-effort shell command parsing."""
import os
import posixpath
import re
import shlex

_GLOB_CHARS = set("*?[")
_SAFE_TOKEN = re.compile(r"^[A-Za-z0-9_.:@+/=,\-]{1,60}$")


def has_glob(pattern):
    return any(c in _GLOB_CHARS for c in pattern)


def literal_prefix(pattern):
    """The folder part of a glob before its first wildcard: 'src/legacy/**' -> 'src/legacy'."""
    parts = []
    for seg in pattern.split("/"):
        if has_glob(seg):
            break
        parts.append(seg)
    return "/".join(parts)


def _glob_regex(pattern):
    i, out = 0, ""
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
            continue
        if pattern.startswith("**", i):
            out += ".*"
            i += 2
            continue
        if c == "*":
            out += "[^/]*"
        elif c == "?":
            out += "[^/]"
        else:
            out += re.escape(c)
        i += 1
    return re.compile("^" + out + "$")


def match_path(pattern, rel):
    """Does a project-relative posix path match a glob? A plain name also covers everything under it."""
    pattern = pattern.strip("/")
    if not pattern or pattern in ("**", "*"):
        return True
    if not has_glob(pattern):
        return rel == pattern or rel.startswith(pattern + "/")
    if pattern.endswith("/**") and rel == pattern[:-3]:  # the folder itself (rm -rf vendor)
        return True
    if "/" not in pattern:  # '*.md' matches at any depth, like .gitignore
        return bool(_glob_regex(pattern).match(posixpath.basename(rel)))
    return bool(_glob_regex(pattern).match(rel))


def normalize_glob(root, pattern):
    """Turn user/model-supplied scope into a project-relative glob, or raise ValueError if it leaves the project."""
    g = str(pattern or "").strip().replace("\\", "/")
    if not g:
        raise ValueError("empty path")
    if g.startswith("~"):
        raise ValueError("home-relative paths are not allowed: use a path inside the project")
    if os.path.isabs(g):
        base = g if has_glob(g) else os.path.realpath(g)
        rel = os.path.relpath(base, root).replace(os.sep, "/")
        if rel == ".." or rel.startswith("../"):
            raise ValueError("path is outside the project")
        g = rel
    trailing = g.endswith("/")
    g = posixpath.normpath(g)
    if g == ".":
        return "**"
    if g == ".." or g.startswith("../"):
        raise ValueError("path is outside the project")
    if len(g) > 200:
        raise ValueError("path too long")
    return g + "/**" if trailing and not has_glob(g) else g


def target_paths(root, cwd, path):
    """All project-relative spellings of a tool's target path (lexical and symlink-resolved).

    Returns [] when the target is outside the project. Both forms are checked so a symlink or a '../'
    detour into a protected folder is still caught.
    """
    if not path or not isinstance(path, str):
        return []
    root = os.path.realpath(root)
    p = os.path.expanduser(path)
    if not os.path.isabs(p):
        p = os.path.join(cwd or root, p)
    lexical = os.path.normpath(p)
    parent, name = os.path.split(lexical)
    real = os.path.join(os.path.realpath(parent), name)
    if os.path.lexists(lexical):
        real = os.path.realpath(lexical)
    # Paths spelled through the unresolved root (e.g. /tmp vs /private/tmp on macOS) are normalised too.
    out = []
    for cand in (lexical, real, os.path.join(root, os.path.relpath(lexical, os.path.realpath(root)))):
        for base in (root, os.path.normpath(root)):
            rel = os.path.relpath(cand, base).replace(os.sep, "/")
            if rel != ".." and not rel.startswith("../") and rel not in out:
                out.append(rel)
    return out


# ---- shell commands -------------------------------------------------------------------------------------
_SPLIT = re.compile(r"\|\||&&|;|\||\n|&(?!>)")
_WRAPPERS = {"sudo", "command", "exec", "time", "nohup", "nice", "env", "builtin", "xargs"}


def _tokens(segment):
    try:
        return shlex.split(segment, comments=True)
    except ValueError:
        return segment.split()


def split_commands(command, _depth=0):
    """Split a shell line into simple commands (token lists), unwrapping sudo/env and `sh -c '...'`."""
    out = []
    if not isinstance(command, str) or _depth > 3:
        return out
    pieces = [command]
    for m in re.finditer(r"\$\(([^()]*)\)|`([^`]*)`", command):  # command substitutions, one level
        pieces.append(m.group(1) or m.group(2) or "")
    for piece in pieces:
        for seg in _SPLIT.split(piece):
            toks = _tokens(seg.strip())
            while toks and (toks[0] in _WRAPPERS or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[0])):
                wrapper = toks[0] in _WRAPPERS
                toks = toks[1:]
                while wrapper and toks and toks[0].startswith("-"):
                    toks = toks[1:]
            if not toks:
                continue
            if posixpath.basename(toks[0]) in ("sh", "bash", "zsh", "dash") and "-c" in toks:
                i = toks.index("-c")
                if i + 1 < len(toks):
                    out.extend(split_commands(toks[i + 1], _depth + 1))
                    continue
            out.append(toks)
    return out


def command_signature(tokens, limit=3):
    """A short, sanitised command head like 'npm run test': safe tokens only, no paths outside, no values."""
    sig = []
    for i, t in enumerate(tokens):
        if len(sig) >= limit:
            break
        if i == 0:
            t = posixpath.basename(t)
        if t.startswith("/") or t.startswith("~") or "=" in t or not _SAFE_TOKEN.match(t):
            break
        if i > 0 and t.startswith("-") and len(sig) >= 2:
            break
        sig.append(t)
    return " ".join(sig)


def command_matches(prefix_tokens, tokens):
    """Token-prefix match: ['npm','test'] matches 'npm test --watch' (program name compared by basename)."""
    if not prefix_tokens or len(tokens) < len(prefix_tokens):
        return False
    head = [posixpath.basename(tokens[0])] + tokens[1:len(prefix_tokens)]
    return head == list(prefix_tokens)


_WRITE_PROGRAMS = {"rm", "mv", "cp", "tee", "truncate", "touch", "mkdir", "rmdir", "ln", "chmod", "chown",
                   "install", "dd", "rsync", "unlink", "patch"}
_READ_PROGRAMS = {"cat", "less", "more", "head", "tail", "grep", "rg", "sed", "awk", "nl", "bat", "view", "open"}


def bash_path_targets(command):
    """Best effort: (op, token) pairs for paths a shell command may read or write."""
    pairs = []
    if not isinstance(command, str):
        return pairs
    for m in re.finditer(r"(?:^|[^<>&0-9])>{1,2}\s*([^\s;&|<>]+)", command):
        pairs.append(("write", m.group(1).strip("'\"")))
    for toks in split_commands(command):
        prog = posixpath.basename(toks[0])
        args = [t for t in toks[1:] if not t.startswith("-")]
        writes = prog in _WRITE_PROGRAMS or (prog in ("sed", "perl") and any(t.startswith("-i") for t in toks)) or \
            (prog == "git" and len(toks) > 1 and toks[1] in ("rm", "mv", "checkout", "restore", "apply"))
        if writes:
            pairs.extend(("write", a) for a in args)
        elif prog in _READ_PROGRAMS:
            pairs.extend(("read", a) for a in args)
    return pairs
