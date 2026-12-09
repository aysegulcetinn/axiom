"""Proof that words came from the user, without keeping what the user wrote.

On UserPromptSubmit (a genuine user event) Axiom keeps only keyed hashes of word pairs of the prompt, for 24 hours,
and only if the prompt passed the secret gate. `axiom remember --evidence "<user's words>"` is accepted as
user-authored when every word pair of the quote appears in one recent prompt. The raw prompt is never stored.
"""
import hashlib
import hmac
import time

from .secretgate import scan_text
from .store import safe_name
from .textutil import words

WINDOW_SECONDS = 24 * 3600
MAX_PROMPTS = 20
MAX_WORDS = 1500
MIN_QUOTE_WORDS = 3


def _pairs(store, text):
    key = store.key().encode()
    ws = _norm(text)[:MAX_WORDS]
    return [hmac.new(key, ("%s %s" % (a, b)).encode(), hashlib.sha256).hexdigest()[:12] for a, b in zip(ws, ws[1:])]


def _norm(text):
    return [w for w in (w.strip("._-/") for w in words(text)) if w]


def _short_hash(store, value):
    return hmac.new(store.key().encode(), str(value).encode(), hashlib.sha256).hexdigest()[:12]


def record_prompt(store, session_id, prompt_id, text):
    """Keep hashes of a user prompt. Returns False (and keeps nothing) if the prompt looks like it holds a secret."""
    if scan_text(text):
        return False
    now = time.time()
    doc = store.read_json("evidence.json", {"prompts": []})
    prompts = [p for p in doc.get("prompts", []) if now - p.get("t", 0) < WINDOW_SECONDS][-(MAX_PROMPTS - 1):]
    prompts.append({"t": int(now), "sid": _short_hash(store, session_id), "pid": safe_name(prompt_id)[:40],
                    "sh": sorted(set(_pairs(store, text)))})
    store.write_json("evidence.json", {"prompts": prompts})
    return True


def verify(store, quote):
    """Return {'at': epoch, 'sid': hash} for the recent user prompt that contains the quote, else None."""
    if not isinstance(quote, str) or len(_norm(quote)) < MIN_QUOTE_WORDS or scan_text(quote):
        return None
    wanted = set(_pairs(store, quote))
    now = time.time()
    for p in reversed(store.read_json("evidence.json", {"prompts": []}).get("prompts", [])):
        if now - p.get("t", 0) < WINDOW_SECONDS and wanted and wanted <= set(p.get("sh", [])):
            return {"at": p["t"], "sid": p.get("sid", "")}
    return None


def quote_hash(store, quote):
    return _short_hash(store, " ".join(_norm(quote)))
