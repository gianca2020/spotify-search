"""Check that quotes an LLM cites actually appear in the evidence it was given."""
from __future__ import annotations

from rapidfuzz import fuzz

from fme.extract import EvidenceItem
from fme.match import normalize

_MIN_PARTIAL_RATIO = 90


def quote_verified(
    source: str,
    quote: str,
    *,
    caption: str,
    track: str,
    transcript: str,
    onscreen: str,
) -> bool:
    """True if `quote` is (fuzzily) found in the text that `source` refers to."""
    text = {
        "caption": caption,
        "track": track,
        "transcript": transcript,
        "onscreen": onscreen,
    }.get(source, "")
    nq, nt = normalize(quote or ""), normalize(text or "")
    if not nq.strip() or not nt.strip():
        return False
    return fuzz.partial_ratio(nq, nt) >= _MIN_PARTIAL_RATIO


def evidence_verified(evidence: list[EvidenceItem], **texts: str) -> bool:
    """An item is verified if any one of its evidence quotes verifies."""
    return any(quote_verified(ev.source, ev.quote, **texts) for ev in evidence)
