"""Deterministic lifecycle: expiry conditions, merged branches, missing and renamed files.

Rules: a git condition only fires on positive proof (refs resolve and ancestry holds). A missing branch or
unreadable repo is never read as 'merged'. A moved file is followed only when git reports the rename.
"""
import datetime
import os
import subprocess

from . import scope as sc
from .store import run_git
from .textutil import now_iso, today


def resolve_commit(root, ref):
    for full in ("refs/heads/%s" % ref, "refs/remotes/origin/%s" % ref, "refs/tags/%s" % ref):
        out = run_git(root, ["rev-parse", "--verify", "--quiet", full + "^{commit}"])
        if out and out.strip():
            return out.strip()
    return None


def default_branch(root):
    out = run_git(root, ["symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"])
    if out and out.strip():
        return out.strip().split("/", 1)[-1]
    for name in ("main", "master", "trunk", "develop"):
        if resolve_commit(root, name):
            return name
    return None


def is_ancestor(root, a, b):
    try:
        p = subprocess.run(["git", "-C", root, "merge-base", "--is-ancestor", a, b], capture_output=True,
                           timeout=3, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return {0: True, 1: False}.get(p.returncode)  # other codes: unknown, never treated as merged


def prepare_condition(root, cond):
    """Called when a memory is recorded. Pins git facts now so later checks compare against proof.
    Returns (condition, status, note)."""
    if cond["type"] == "review":
        return cond, "needs_review", cond.get("note") or "condition needs a person to check"
    if cond["type"] != "until_merged":
        return cond, "active", ""
    into = cond.get("into") or default_branch(root)
    if not into:
        return dict(cond, into=""), "needs_review", "could not find the branch it should be merged into"
    branch_sha = resolve_commit(root, cond["branch"])
    into_sha = resolve_commit(root, into)
    if not branch_sha or not into_sha:
        return dict(cond, into=into), "needs_review", "branch '%s' not found in this repository" % cond["branch"]
    if is_ancestor(root, branch_sha, into_sha):
        return dict(cond, into=into, branch_sha=branch_sha), "needs_review", \
            "branch '%s' already looks merged into '%s'" % (cond["branch"], into)
    return dict(cond, into=into, branch_sha=branch_sha), "active", ""


def condition_met(root, cond):
    """True only on positive proof; False if not met; None if it cannot be decided."""
    t = cond.get("type")
    if t == "until_date":
        try:
            return datetime.date.fromisoformat(today()) > datetime.date.fromisoformat(cond["value"])
        except (KeyError, ValueError):
            return None
    if t == "until_merged":
        into_sha = resolve_commit(root, cond.get("into") or "")
        tip = resolve_commit(root, cond.get("branch") or "") or cond.get("branch_sha")
        if not into_sha or not tip:
            return None
        return is_ancestor(root, tip, into_sha)
    if t in ("until_path_exists", "until_path_absent"):
        p = cond.get("value") or ""
        exists = os.path.exists(os.path.join(root, sc.literal_prefix(p) if sc.has_glob(p) else p))
        return exists if t == "until_path_exists" else not exists
    return False


def git_renames(root):
    """Map old -> new for renames git can prove: staged/unstaged against HEAD, then recent history."""
    found = {}
    out = run_git(root, ["diff", "-M", "--name-status", "HEAD"]) or ""
    out += run_git(root, ["log", "-M", "--diff-filter=R", "--name-status", "--format=", "-n", "200"]) or ""
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[0].startswith("R"):
            found.setdefault(parts[1], parts[2])
    return found


def follow_rename(root, missing, renames):
    """New location of a missing file or folder, if git proves it moved and the new place exists."""
    if missing in renames and os.path.exists(os.path.join(root, renames[missing])):
        return renames[missing]
    prefix = missing.rstrip("/") + "/"
    targets = set()
    for old, new in renames.items():
        if old.startswith(prefix):
            rest = old[len(prefix):]
            if new.endswith("/" + rest):
                targets.add(new[: -len(rest) - 1])
    if len(targets) == 1:
        new_dir = targets.pop()
        if os.path.isdir(os.path.join(root, new_dir)):
            return new_dir
    return None


def _swap(pattern, old, new):
    if pattern == old:
        return new
    if pattern.startswith(old + "/"):
        return new + pattern[len(old):]
    return pattern


def sweep(root, memories, session_hash=None, ending=False):
    """Apply lifecycle rules in place. Returns a list of (memory_id, change) for reporting."""
    changes = []
    renames = None
    for m in memories:
        if m.get("status") not in ("active", "needs_review", "stale"):
            continue
        cond = m.get("condition") or {"type": "none"}
        if cond.get("type") == "session":
            if ending or (session_hash and m.get("source", {}).get("sid") not in ("", session_hash)):
                _set(m, "expired", "session ended")
                changes.append((m["id"], "expired: session ended"))
            continue
        met = condition_met(root, cond) if m["status"] == "active" else None
        if met:
            _set(m, "expired", "condition met: %s" % cond["type"])
            changes.append((m["id"], "expired: %s" % _describe(cond)))
            continue
        missing = [a for a in m.get("anchors", []) if not os.path.exists(os.path.join(root, a))]
        if not missing:
            if m["status"] == "stale":
                _set(m, "active", "anchor found again")
                changes.append((m["id"], "active again: files are back"))
            continue
        if renames is None:
            renames = git_renames(root)
        moved = {a: follow_rename(root, a, renames) for a in missing}
        if all(moved.values()):
            for old, new in moved.items():
                m["anchors"] = [_swap(a, old, new) for a in m["anchors"]]
                m["scope"]["paths"] = [_swap(p, old, new) for p in m["scope"]["paths"]]
                if m.get("enforce") and m["enforce"].get("paths"):
                    m["enforce"]["paths"] = [_swap(p, old, new) for p in m["enforce"]["paths"]]
                m.setdefault("history", []).append({"at": now_iso(), "event": "moved %s -> %s" % (old, new)})
                changes.append((m["id"], "followed rename %s -> %s" % (old, new)))
            m["updated_at"] = now_iso()
        elif m["status"] == "active":
            _set(m, "stale", "missing: %s" % ", ".join(a for a, n in moved.items() if not n))
            changes.append((m["id"], "stale: %s no longer exists" % ", ".join(a for a, n in moved.items() if not n)))
    return changes


def _set(m, status, why):
    m["status"] = status
    m["updated_at"] = now_iso()
    m.setdefault("history", []).append({"at": m["updated_at"], "event": "%s (%s)" % (status, why)})
    m["history"] = m["history"][-10:]


def _describe(cond):
    t = cond.get("type")
    if t == "until_date":
        return "date %s passed" % cond.get("value")
    if t == "until_merged":
        return "branch %s merged into %s" % (cond.get("branch"), cond.get("into"))
    if t == "until_path_exists":
        return "%s now exists" % cond.get("value")
    if t == "until_path_absent":
        return "%s is gone" % cond.get("value")
    return t


def describe(cond):
    return _describe(cond) if cond and cond.get("type") not in (None, "none") else ""


def condition_text(cond):
    t = (cond or {}).get("type")
    if t == "until_date":
        return "until %s" % cond.get("value")
    if t == "until_merged":
        return "until %s is merged into %s" % (cond.get("branch"), cond.get("into") or "the main branch")
    if t == "until_path_exists":
        return "until %s exists" % cond.get("value")
    if t == "until_path_absent":
        return "while %s exists" % cond.get("value")
    if t == "session":
        return "this session only"
    if t == "review":
        return "condition needs review"
    return ""

