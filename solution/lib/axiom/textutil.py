"""Small, deterministic text helpers shared by every module."""
import re
import time

_WORD = re.compile(r"[a-z0-9][a-z0-9_.\-/]*")
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")

STOP = frozenset(
    """a an the and or but if then else of to in on at for from by with without is are was were be been
    being this that these those it its we you i me my our your they them their do does did done not no never
    always should must can could would will shall please use using used just also only all any some more most
    very so as than too into onto over under about here there when where what which who how why let lets let's
    us ok okay yes now make made want need get got keep file files code project""".split()
)


def words(text):
    return _WORD.findall((text or "").lower())


def stem(word):
    for suffix in ("ing", "ies", "es", "ed", "s"):
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            return word[: -len(suffix)] + ("y" if suffix == "ies" else "")
    return word


def content_words(text):
    out = []
    for w in words(text):
        w = w.strip("./-_")
        if len(w) > 1 and w not in STOP:
            out.append(stem(w))
    return out


def terms(text):
    """Content words with path/identifier separators split: 'run_tests.py' -> run, test, py."""
    return content_words(re.sub(r"[_\-/.:]+", " ", (text or "").lower()))


def subject_key(text):
    """Normalised key for 'what a memory is about': order, case, punctuation and plurals do not matter."""
    flat = re.sub(r"[_\-/.:]+", " ", (text or "").lower())
    return " ".join(sorted(set(content_words(flat))))[:120]


def jaccard(a, b):
    a, b = set(a), set(b)
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def clip(text, limit):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def for_context(text, limit=300):
    """Make stored or repository text safe to show to the model: one line, no control chars, no tags."""
    text = _CTRL.sub(" ", str(text or ""))
    text = text.replace("<", "‹").replace(">", "›")
    return clip(text, limit)


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def today():
    return time.strftime("%Y-%m-%d", time.gmtime())
