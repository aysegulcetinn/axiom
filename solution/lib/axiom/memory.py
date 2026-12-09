"""The memory collection: add with dedupe / supersede / conflict checks, revoke, and scoped retrieval."""
import os
import secrets

from . import lifecycle
from . import scope as sc
from .textutil import content_words, for_context, jaccard, now_iso, terms

FILE = "memory.json"
LIVE = ("active",)
OPEN = ("active", "needs_review", "stale")
MAX_RECORDS = 400


def load(store):
    doc = store.read_json(FILE, None)
    if not isinstance(doc, dict) or not isinstance(doc.get("memories"), list):
        doc = {"version": 1, "memories": []}
    return doc


def save(store, doc):
    mems = doc["memories"]
    if len(mems) > MAX_RECORDS:  # drop the oldest closed records first, never open ones
        closed = [m for m in mems if m.get("status") not in OPEN]
        closed.sort(key=lambda m: m.get("updated_at", ""))
        drop = {m["id"] for m in closed[: len(mems) - MAX_RECORDS]}
        doc["memories"] = [m for m in mems if m["id"] not in drop]
    store.write_json(FILE, doc)


def get(doc, mid):
    for m in doc["memories"]:
        if m["id"] == mid:
            return m
    return None


def trust(m):
    src = m.get("source", {})
    return 2 if src.get("actor") == "user" and src.get("verified") else 1


def _paths_overlap(a, b):
    if not a and not b:
        return True
    if not a or not b:
        return False
    for p in a:
        for q in b:
            lp, lq = sc.literal_prefix(p) or p, sc.literal_prefix(q) or q
            if p == q or sc.match_path(p, lq) or sc.match_path(q, lp) or lp.startswith(lq) or lq.startswith(lp):
                return True
    return False


def scopes_overlap(a, b):
    return _paths_overlap(a["scope"]["paths"], b["scope"]["paths"])


def add(doc, fields, source, status="active", supersedes=(), note=""):
    """Insert a memory. Returns (result, record, info) where result is created|duplicate|conflict."""
    new = dict(fields)
    new_words = content_words(new["statement"])
    open_mems = [m for m in doc["memories"] if m.get("status") in OPEN]

    for m in open_mems:  # near-identical statement in an overlapping scope: refresh, do not add a line
        if scopes_overlap(m, new) and jaccard(content_words(m["statement"]), new_words) >= 0.75:
            if trust({"source": source}) >= trust(m):
                if new.get("rationale"):
                    m["rationale"] = new["rationale"]
                if source.get("verified") and not m["source"].get("verified"):
                    m["source"] = source
                if new.get("enforce") and not m.get("enforce"):
                    m["enforce"] = new["enforce"]
                m["updated_at"] = now_iso()
            return "duplicate", m, {}

    targets = [m for m in open_mems if m["subject_key"] == new["subject_key"] and scopes_overlap(m, new)]
    targets += [m for m in open_mems if m["id"] in supersedes and m not in targets]
    stronger = [m for m in targets if trust(m) > trust({"source": source})]
    if stronger:
        return "conflict", stronger[0], {"why": "an existing user-confirmed memory says otherwise"}

    rec = dict(new, id="m_" + secrets.token_hex(3), source=source, status=status, created_at=now_iso(),
               updated_at=now_iso(), supersedes=[m["id"] for m in targets], superseded_by=None, hits=0,
               history=[{"at": now_iso(), "event": "created" + (" (%s)" % note if note else "")}])
    if rec.get("enforce"):
        rec["enforce"]["violations"] = 0
    for m in targets:
        m["status"] = "superseded"
        m["superseded_by"] = rec["id"]
        m["updated_at"] = now_iso()
        m.setdefault("history", []).append({"at": now_iso(), "event": "superseded by %s" % rec["id"]})
    similar = [m["id"] for m in open_mems if m not in targets and scopes_overlap(m, new) and
               jaccard(content_words(m["statement"]), new_words) >= 0.4]
    doc["memories"].append(rec)
    return "created", rec, {"superseded": [m["id"] for m in targets], "similar": similar}


def revoke(doc, m, why="revoked by the user"):
    m["status"] = "revoked"
    m["updated_at"] = now_iso()
    m.setdefault("history", []).append({"at": now_iso(), "event": why})


# ---- retrieval ------------------------------------------------------------------------------------------
def line(m, with_why=True):
    src = m.get("source", {})
    who = "user" if src.get("actor") == "user" and src.get("verified") else (
        "learned from a failure" if src.get("actor") == "failure" else "unconfirmed")
    parts = ["- [%s] %s (%s, %s): %s" % (m["id"], m["kind"], who, (m.get("created_at") or "")[:10],
                                         for_context(m["statement"], 220))]
    if with_why and m.get("rationale"):
        parts.append(" Why: %s." % for_context(m["rationale"], 160).rstrip("."))
    cond = lifecycle.condition_text(m.get("condition"))
    if cond:
        parts.append(" [%s]" % cond)
    e = m.get("enforce")
    if e and e.get("authorized") and e.get("level") in ("prohibition", "standard"):
        parts.append(" [enforced: %s]" % ("blocked" if e["level"] == "prohibition" else
                                          "blocked after %d breaks" % e["threshold"]))
    return "".join(parts)


def _fit(lines, budget):
    out, used = [], 0
    for ln in lines:
        if used + len(ln) + 1 > budget:
            break
        out.append(ln)
        used += len(ln) + 1
    return out


def _rank(m):
    e = m.get("enforce") or {}
    return (1 if e.get("authorized") else 0, trust(m), m.get("updated_at", ""))


def digest(doc, budget=1400):
    live = [m for m in doc["memories"] if m.get("status") in LIVE]
    glob = [m for m in live if m["scope"].get("always")]
    glob.sort(key=_rank, reverse=True)
    lines = _fit([line(m) for m in glob], budget)
    scoped = len(live) - len(glob)
    review = [m for m in doc["memories"] if m.get("status") in ("needs_review", "stale")]
    return lines, scoped, review


def for_prompt(doc, text, budget=1100, limit=5):
    want = set(terms(text))
    raw = (text or "").lower()
    scored = []
    for m in doc["memories"]:
        if m.get("status") not in LIVE or m["scope"].get("always"):
            continue
        s = m["scope"]
        score = 3 * len(want & {w for k in s["keywords"] for w in terms(k)})
        score += 3 * len(want & set(terms(m.get("subject", ""))))
        score += len(want & set(terms(m["statement"])))
        for p in s["paths"] + [c for c in s["commands"]]:
            lit = sc.literal_prefix(p) if sc.has_glob(p) else p
            if lit and lit.lower() in raw:
                score += 4
        if score >= 3:
            scored.append((score, _rank(m), m))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    picked = [m for _, _, m in scored[:limit]]
    return picked, _fit([line(m) for m in picked], budget)


def _op_match(op, ops):
    if not ops:
        return True
    change = {"edit", "write"}
    return op in ops or (op in change and bool(change & set(ops)))


def for_tool(doc, op, rels, commands, budget=900, limit=4):
    picked = []
    for m in doc["memories"]:
        if m.get("status") not in LIVE or m["scope"].get("always"):
            continue
        s = m["scope"]
        hit = False
        if rels and s["paths"] and _op_match(op, s["ops"]):
            hit = any(sc.match_path(p, r) for p in s["paths"] for r in rels)
        if not hit and commands and s["commands"]:
            hit = any(sc.command_matches(c.split(), toks) for c in s["commands"] for toks in commands)
        if hit:
            picked.append(m)
    picked.sort(key=_rank, reverse=True)
    picked = picked[:limit]
    return picked, _fit([line(m) for m in picked], budget)


def claude_md_candidates(root, fields, limit=3):
    """Hand-written instruction lines that may say the opposite of a new memory (for a proposed edit)."""
    subject = set(content_words(fields.get("subject", "")))
    stmt = set(content_words(fields["statement"]))
    files = ["CLAUDE.md", os.path.join(".claude", "CLAUDE.md"), "CLAUDE.local.md"]
    rules_dir = os.path.join(root, ".claude", "rules")
    if os.path.isdir(rules_dir):
        files += [os.path.join(".claude", "rules", f) for f in sorted(os.listdir(rules_dir)) if f.endswith(".md")][:20]
    out = []
    for rel in files:
        p = os.path.join(root, rel)
        try:
            with open(p, encoding="utf-8") as fh:
                text = fh.read(200000)
        except (OSError, UnicodeDecodeError):
            continue
        in_worklog = False
        for n, ln in enumerate(text.splitlines(), 1):
            if "<work-log>" in ln:
                in_worklog = True
            if "</work-log>" in ln:
                in_worklog = False
                continue
            if in_worklog or not ln.strip() or ln.lstrip().startswith("#"):
                continue
            words = set(content_words(ln))
            if (subject and subject <= words) or (len(words & stmt) >= 2 and jaccard(words, stmt) >= 0.25):
                out.append({"file": rel, "line": n, "text": for_context(ln.strip(), 160)})
                if len(out) >= limit:
                    return out
    return out

