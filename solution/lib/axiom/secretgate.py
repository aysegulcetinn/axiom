"""Conservative secret detection. Every value Axiom persists passes through scan_obj() first.

This is pattern and entropy matching: it lowers the risk of keeping a secret, it does not guarantee it.
When anything looks like a credential, the whole write is refused (never redacted-and-kept).
"""
import math
import re

# Known token formats. Patterns are written so the repository's own secret scan does not match this file.
_KNOWN = [
    ("anthropic_key", r"\bsk-ant-[A-Za-z0-9_\-]{16,}"),
    ("openai_style_key", r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_\-]{20,}"),
    ("github_token", r"\b(?:ghp|gho|ghs|ghu|ghr)_[A-Za-z0-9]{20,}"),
    ("github_pat", r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    ("gitlab_token", r"\bglpat-[A-Za-z0-9_\-]{16,}"),
    ("npm_token", r"\bnpm_[A-Za-z0-9]{20,}"),
    ("aws_access_key", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    ("slack_token", r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"),
    ("slack_webhook", r"hooks\.slack\.com/services/[A-Za-z0-9/]+"),
    ("google_api_key", r"\bAIza[0-9A-Za-z_\-]{30,}"),
    ("stripe_key", r"\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{10,}"),
    ("huggingface_token", r"\bhf_[A-Za-z0-9]{20,}"),
    ("jwt", r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{4,}"),
    ("private_key", r"-{5}BEGIN[A-Z ]{0,30}PRIVATE KEY-{5}"),
    ("url_credentials", r"\b[a-z][a-z0-9+.\-]{1,20}://[^\s/@:]+:[^\s/@]+@"),
    ("auth_header", r"(?i)\b(?:bearer|basic)\s+[A-Za-z0-9._~+/=\-]{12,}"),
]

_SENSITIVE_NAME = r"(?:SECRET|TOKEN|PASSWORD|PASSWD|PWD|PASSPHRASE|API_?KEY|ACCESS_?KEY|PRIVATE_?KEY|CREDENTIALS?|AUTH_?(?:TOKEN|KEY|SECRET)|SESSION_?KEY|CLIENT_?SECRET|SIGNING_?KEY|DSN|COOKIE)"

_CONTEXT = [
    # NAME=value / name: value where the name says it is sensitive
    ("sensitive_assignment",
     r"(?i)\b[A-Z0-9_]*" + _SENSITIVE_NAME + r"[A-Z0-9_]*\s*[:=]\s*['\"]?[^\s'\",;]{3,}"),
    # prose: "the password is hunter2", "set the token to abc123" (catches low-entropy passwords)
    ("credential_phrase",
     r"(?i)\b(?:password|passwd|passphrase|passcode|pin|secret|api[ _\-]?key|access[ _\-]?key|token|credentials?)"
     r"\s+(?:is|was|are|=|:|to|of)\s+['\"`]?"
     r"(?!(?:required|needed|missing|empty|set|stored|in|on|at|the|a|an|not|never|always|hashed|rotated|managed|"
     r"kept|loaded|read|provided|configured|defined|available|invalid|expired|wrong|correct|used|sent|handled|"
     r"checked|validated|generated|created|ignored|optional|from|via|by|for|with|and|or|this|that|it)\b)"
     r"[^\s'\"`]{3,}"),
    ("connection_string", r"(?i)\b(?:server|host|data source)=[^;]+;[^\n]*(?:password|pwd)=[^;\s]+"),
]

_COMPILED = [(n, re.compile(p)) for n, p in _KNOWN + _CONTEXT]
_ENV_VALUE = re.compile(r"\b[A-Z][A-Z0-9_]{2,}=([^\s'\"]{12,})")
_CANDIDATE = re.compile(r"[A-Za-z0-9+=_\-]{24,}")
_HEX = re.compile(r"^[0-9a-f]+$")


def _entropy(s):
    if not s:
        return 0.0
    counts = {}
    for ch in s:
        counts[ch] = counts.get(ch, 0) + 1
    return -sum((c / len(s)) * math.log2(c / len(s)) for c in counts.values())


def _looks_random(tok):
    if _HEX.match(tok):  # lowercase hex: hashes and commit ids, which Axiom itself stores
        return False
    classes = sum(bool(re.search(p, tok)) for p in (r"[a-z]", r"[A-Z]", r"[0-9]"))
    digits = len(re.findall(r"[0-9]", tok))
    return classes == 3 and digits >= 2 and _entropy(tok) >= 3.8


def scan_text(text):
    """Return the names of the rules a string trips. Empty list means nothing suspicious was found."""
    if not isinstance(text, str) or not text:
        return []
    hits = [name for name, rx in _COMPILED if rx.search(text)]
    for m in _ENV_VALUE.finditer(text):
        if _looks_random(m.group(1)) or _entropy(m.group(1)) >= 4.0:
            hits.append("env_assignment")
            break
    for tok in _CANDIDATE.findall(text):
        if _looks_random(tok):
            hits.append("high_entropy")
            break
    return sorted(set(hits))


def scan_obj(obj, _depth=0):
    """Scan every string in a JSON-like value, keys included."""
    if _depth > 20:
        return ["too_deep"]
    if isinstance(obj, str):
        return scan_text(obj)
    hits = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            hits.update(scan_text(str(k)))
            hits.update(scan_obj(v, _depth + 1))
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            hits.update(scan_obj(v, _depth + 1))
    return sorted(hits)


class SecretRejected(Exception):
    def __init__(self, reasons):
        super().__init__("refused to store: looks like a credential (%s)" % ", ".join(reasons))
        self.reasons = reasons
