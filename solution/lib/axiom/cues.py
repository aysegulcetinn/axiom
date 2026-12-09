"""Cheap cue detection. It only prioritises: the main Claude session does the actual interpretation."""
import re

_CUES = [
    ("decision", r"\b(?:from now on|going forward|in this (?:project|repo)|(?:we|i|the team)\s+(?:have\s+)?(?:decided|agreed|chose|settled|standardi[sz]ed)|let'?s\s+(?:always|never|stick with|go with|standardi[sz]e)|remember (?:that|to)|keep in mind|make sure (?:to|you) always)\b"),
    ("prohibition", r"\b(?:never|don'?t\s+(?:ever\s+)?(?:touch|edit|modify|change|use|run|commit|push|delete|add|call|import|install|create|rename)|do not\s+(?:ever\s+)?(?:touch|edit|modify|change|use|run|commit|push|delete|add|call|import|install|create|rename)|must not|mustn'?t|should(?: not|n'?t)|(?:nobody|no one|no-one)\s+(?:should|may|can|must)|leave\b.{0,40}\balone|hands off|off[- ]limits|is frozen|not allowed)\b"),
    ("temporary", r"\b(?:until|till|for now|temporarily|for the time being|this (?:week|sprint|month)|while (?:the|we|i)\b)"),
    ("revocation", r"\b(?:no longer|not anymore|any ?more\b|stop (?:using|doing)|(?:forget|revoke|drop|lift|remove) (?:that|the|this) (?:rule|decision|restriction)|you can (?:now )?(?:touch|edit|use|run))"),
    ("preference", r"\b(?:instead of|rather than|prefer(?:red)?|use \S+ not \S+|we use|this project uses)\b"),
    ("correction", r"\b(?:i told you|i said|as i said|again\b|that'?s (?:wrong|not how)|not like that|wrong (?:again|way)|why did you)"),
    ("rule", r"\b(?:always|must|required|mandatory)\b"),
    ("rationale", r"\b(?:because|the reason|so that|since (?:the|we|it|our))\b"),
]
_COMPILED = [(k, re.compile(p, re.I)) for k, p in _CUES]
STRONG = {"decision", "prohibition", "temporary", "revocation", "preference", "correction"}
PROHIBITION_WORDS = re.compile(r"\b(?:never|(?:nobody|no one|no-one|none of us)\s+(?:should|may|can|is allowed to|must)|don'?t|do not|must not|mustn'?t|shouldn'?t|should not|not allowed|forbid\w*|avoid|stop|leave\b.{0,40}\balone|hands off|off[- ]limits|frozen|no\s+\w+)\b", re.I)
DIRECTIVE_WORDS = re.compile(r"\b(?:always|never|must|should|use|prefer|don'?t|do not|instead|only|required|from now on|going forward|avoid|stop|until)\b", re.I)
REVOKE_WORDS = re.compile(r"\b(?:forget|revoke|drop|lift|remove|delete|cancel|undo|ignore|no longer|not anymore|any ?more|can now|you can|is fine now|allowed now|ok to|okay to|done with|over now|merged)\b", re.I)


def detect(text):
    text = text or ""
    return [k for k, rx in _COMPILED if rx.search(text)]


def strength(kinds):
    """'high' when a durable-sounding cue is present, 'low' for weaker hints, '' for none."""
    if any(k in STRONG for k in kinds) or ("rule" in kinds and "rationale" in kinds):
        return "high"
    return "low" if kinds else ""
