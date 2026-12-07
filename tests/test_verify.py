"""Tests for quote verification against the evidence texts."""
from fme.extract import EvidenceItem
from fme.verify import evidence_verified, quote_verified

_TEXTS = dict(caption="best songs of 2024 #fyp", track="Omaha Moby Grape",
              transcript="ok so this one is Moby Grape, Omaha. so good", onscreen="1. Omaha - Moby Grape")


def test_quote_found_in_transcript():
    assert quote_verified("transcript", "Moby Grape, Omaha", **_TEXTS)


def test_matching_ignores_case_and_punctuation():
    assert quote_verified("transcript", "MOBY GRAPE OMAHA!!", **_TEXTS)


def test_quote_not_in_evidence_is_rejected():
    assert not quote_verified("transcript", "Cosmia by Joanna Newsom", **_TEXTS)


def test_each_source_reads_its_own_text():
    assert quote_verified("onscreen", "1. Omaha - Moby Grape", **_TEXTS)
    assert quote_verified("caption", "best songs of 2024", **_TEXTS)
    assert quote_verified("track", "Omaha", **_TEXTS)
    # a quote that only exists in the transcript is not verified as on-screen text
    assert not quote_verified("onscreen", "ok so this one is Moby Grape", **_TEXTS)


def test_empty_text_or_quote_or_unknown_source_is_not_verified():
    assert not quote_verified("transcript", "Omaha", **{**_TEXTS, "transcript": ""})
    assert not quote_verified("transcript", "", **_TEXTS)
    assert not quote_verified("telepathy", "Omaha", **_TEXTS)


def test_evidence_verified_if_any_quote_verifies():
    ev = [EvidenceItem(source="transcript", quote="never said this"),
          EvidenceItem(source="onscreen", quote="Omaha - Moby Grape")]
    assert evidence_verified(ev, **_TEXTS)


def test_evidence_verified_false_when_none_verify_or_empty():
    assert not evidence_verified([EvidenceItem(source="transcript", quote="nope nope")], **_TEXTS)
    assert not evidence_verified([], **_TEXTS)
