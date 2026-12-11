"""Unit tests for extraction logic — no LLM calls, no network."""
import json
import subprocess
from unittest.mock import MagicMock, patch

import pytest

from fme.extract import (
    ExtractionError,
    ExtractionItem,
    ExtractionResult,
    _claude_subprocess,
    extract,
    is_creator_audio,
    parse_llm_response,
)

# ---------------------------------------------------------------------------
# is_creator_audio
# ---------------------------------------------------------------------------

def test_creator_audio_original_sound():
    """"original sound" is the creator's own audio, not a song."""
    assert is_creator_audio("original sound", "someuser") is True

def test_creator_audio_localized():
    """Non-English "original sound" labels (e.g. Dutch) are recognised too."""
    assert is_creator_audio("origineel geluid", "someuser") is True

def test_creator_audio_uploader_match():
    """A track credited to the uploader is treated as their own audio."""
    assert is_creator_audio("cool track - artist123", "artist123") is True

def test_creator_audio_real_track():
    """A real song title is not treated as creator audio."""
    assert is_creator_audio("Fade Into You", "Mazzy Star") is False

def test_creator_audio_real_track_with_different_uploader():
    """A real song posted by someone else is not treated as creator audio."""
    assert is_creator_audio("The Rat", "somerandomperson") is False


# ---------------------------------------------------------------------------
# parse_llm_response
# ---------------------------------------------------------------------------

VALID_JSON = """\
```json
{"video_type": "song_feature", "items": [{"kind": "song", "artist": "Mazzy Star", "title": "Fade Into You", "is_cover": false, "original_artist": null, "evidence": [{"source": "caption", "quote": "Fade Into You"}], "confidence": 0.95}]}
```
"""

def test_parse_llm_response_strips_fences():
    """Claude's JSON is read even when wrapped in ```json fences."""
    result = parse_llm_response(VALID_JSON)
    assert isinstance(result, ExtractionResult)
    assert result.video_type == "song_feature"
    assert len(result.items) == 1
    assert result.items[0].artist == "Mazzy Star"

def test_parse_llm_response_bare_json():
    """Plain JSON with no fences is read."""
    bare = '{"video_type": "not_music_rec", "items": []}'
    result = parse_llm_response(bare)
    assert result.video_type == "not_music_rec"
    assert result.items == []

def test_parse_llm_response_ignores_text_after_json():
    """A note Claude adds after the JSON doesn't break parsing."""
    trailing = '{"video_type": "not_music_rec", "items": []}\n\nNote: no music was recommended.'
    result = parse_llm_response(trailing)
    assert result.video_type == "not_music_rec"


def test_parse_llm_response_ignores_text_before_json():
    """Text Claude adds before the JSON doesn't break parsing."""
    result = parse_llm_response('Here is the JSON:\n{"video_type": "not_music_rec", "items": []}')
    assert result.video_type == "not_music_rec"


def test_parse_llm_response_truncated_json_still_raises():
    """Cut-off JSON is an error, not silently treated as empty."""
    with pytest.raises(ExtractionError):
        parse_llm_response('{"video_type": "song_feature", "items": [')


def test_parse_llm_response_invalid_raises_extraction_error():
    """A reply with no JSON at all is an ExtractionError."""
    with pytest.raises(ExtractionError):
        parse_llm_response("not json at all")


# ---------------------------------------------------------------------------
# extract — with injected fake LLM
# ---------------------------------------------------------------------------

def _fake_llm_song(prompt: str) -> str:
    return '{"video_type": "song_feature", "items": [{"kind": "song", "artist": "The Walkmen", "title": "The Rat", "is_cover": false, "original_artist": null, "evidence": [{"source": "caption", "quote": "The Rat"}], "confidence": 0.9}]}'


def _fake_llm_empty(prompt: str) -> str:
    return '{"video_type": "not_music_rec", "items": []}'


def test_extract_uses_injected_llm():
    """extract uses the fake LLM passed in, so tests never call real Claude."""
    result = extract(
        description="The Rat by The Walkmen is so good",
        track="original sound",
        artists=["someuser"],
        uploader="someuser",
        llm_fn=_fake_llm_song,
    )
    assert result.video_type == "song_feature"
    assert result.items[0].title == "The Rat"


def test_extract_track_fallback_when_no_llm_findings():
    """If the creator named nothing, the attached TikTok song is used (a "song I liked" video)."""
    result = extract(
        description="just a vibe",
        track="Fade Into You",
        artists=["Mazzy Star"],
        uploader="differentuser",
        llm_fn=_fake_llm_empty,
    )
    assert result.video_type == "song_feature"
    assert len(result.items) == 1
    assert result.items[0].title == "Fade Into You"
    assert result.items[0].evidence[0].source == "track"


def test_extract_no_fallback_when_creator_audio():
    """That fallback never uses the creator's own "original sound"."""
    result = extract(
        description="just a vibe",
        track="original sound",
        artists=["someuser"],
        uploader="someuser",
        llm_fn=_fake_llm_empty,
    )
    assert result.video_type == "not_music_rec"
    assert result.items == []


def test_extract_track_ignored_when_llm_found_something():
    """If the creator recommended something, the attached background song is ignored."""
    result = extract(
        description="The Rat by The Walkmen",
        track="Fade Into You",
        artists=["Mazzy Star"],
        uploader="differentuser",
        llm_fn=_fake_llm_song,
    )
    # LLM found something → track is NOT used as fallback
    assert all(item.title != "Fade Into You" for item in result.items)


def _llm_with_items(*items: tuple[str, str, list[tuple[str, str]]]):
    """Fake LLM returning (artist, title, [(source, quote), ...]) song items."""
    payload = {"video_type": "song_list", "items": [
        {"kind": "song", "artist": a, "title": t, "confidence": 0.9,
         "evidence": [{"source": s, "quote": q} for s, q in ev]}
        for a, t, ev in items
    ]}
    return lambda prompt: json.dumps(payload)


def test_extract_drops_track_only_item_when_creator_named_songs():
    """Background music the LLM listed (track as its only source) is dropped when the creator named songs."""
    result = extract(
        description="five songs", track="Fade Into You", artists=["Mazzy Star"],
        uploader="differentuser",
        llm_fn=_llm_with_items(
            ("The Walkmen", "The Rat", [("transcript", "The Rat by The Walkmen")]),
            ("Mazzy Star", "Fade Into You", [("track", "Fade Into You")]),
        ),
    )
    assert [i.title for i in result.items] == ["The Rat"]


def test_extract_keeps_track_only_item_when_nothing_else_named():
    """If the attached track is the only song, it's kept (via the fallback)."""
    result = extract(
        description="just a vibe", track="Fade Into You", artists=["Mazzy Star"],
        uploader="differentuser",
        llm_fn=_llm_with_items(("Mazzy Star", "Fade Into You", [("track", "Fade Into You")])),
    )
    # Track-only items are removed, then the unchanged fallback returns the attached track.
    assert [i.title for i in result.items] == ["Fade Into You"]
    assert result.items[0].evidence[0].source == "track"


def test_extract_adds_attached_track_when_creator_named_its_artist():
    # The LLM recommended only the artist; the background song is that artist's showcase.
    """If the creator names the artist of the background song, that song is added too."""
    llm = _llm_with_items(("Audrey Hobert", "", [("caption", "audrey hobert")]))
    result = extract(
        description="audrey hobert", track="Shooting star", artists=["Audrey Hobert"],
        uploader="differentuser", llm_fn=llm,
    )
    assert [(i.artist, i.title) for i in result.items] == [
        ("Audrey Hobert", ""), ("Audrey Hobert", "Shooting star"),
    ]
    assert result.items[-1].evidence[0].source == "track"


def test_extract_artist_match_is_fuzzy():
    """That artist check tolerates small spelling differences ("Nudes" vs "Nudz")."""
    llm = _llm_with_items(("The Crying Nudes", "", [("transcript", "the crying nudes")]))
    result = extract(
        description="x", track="New York Mystic Pretty", artists=["The Crying Nudz"],
        uploader="differentuser", llm_fn=llm,
    )
    assert [i.title for i in result.items] == ["", "New York Mystic Pretty"]


def test_extract_checks_every_attached_artist():
    """Every credited artist on the attached track is checked, not just the first."""
    llm = _llm_with_items(("Geese", "", [("caption", "geese")]))
    result = extract(
        description="x", track="Au Pays du Cocaine", artists=["Cameron Winter", "Geese"],
        uploader="differentuser", llm_fn=llm,
    )
    assert [i.title for i in result.items] == ["", "Au Pays du Cocaine"]


def test_extract_does_not_add_track_by_unnamed_artist():
    """The background song is not added when its artist was never mentioned."""
    llm = _llm_with_items(("The Walkmen", "The Rat", [("transcript", "The Rat")]))
    result = extract(
        description="x", track="Fade Into You", artists=["Mazzy Star"],
        uploader="differentuser", llm_fn=llm,
    )
    assert [i.title for i in result.items] == ["The Rat"]


def test_extract_adds_track_when_artist_named_in_caption_without_an_item():
    # Geese-style: the caption names the band but the LLM extracted a different artist.
    """The background song is added if its artist is named anywhere in the caption text."""
    llm = _llm_with_items(("Cameron Winter", "If You Turn Back Now", [("transcript", "if you turn back now")]))
    result = extract(
        description="Back on my geese bullshit", track="Au Pays du Cocaine",
        artists=["Geese"], uploader="differentuser", llm_fn=llm,
    )
    assert [i.title for i in result.items] == ["If You Turn Back Now", "Au Pays du Cocaine"]


@pytest.mark.parametrize("field", ["transcript", "onscreen_text"])
def test_extract_artist_text_match_also_checks_transcript_and_onscreen(field):
    """Artist mentions in the voiceover or on-screen text count too."""
    llm = _llm_with_items(("The Walkmen", "The Rat", [("caption", "The Rat")]))
    result = extract(
        description="x", track="Au Pays du Cocaine", artists=["Geese"],
        uploader="differentuser", llm_fn=llm, **{field: "this is the new GEESE record"},
    )
    assert [i.title for i in result.items] == ["The Rat", "Au Pays du Cocaine"]


@pytest.mark.parametrize("artist, text", [
    ("War", "war is bad"),          # short name used as an ordinary word
    ("Fine", "I'm doing fine"),
    ("Beach", "beachy summer vibes"),  # long enough, but only a substring of another word
])
def test_extract_artist_text_match_ignores_short_names_and_substrings(artist, text):
    """Short names ("War") and partial words ("beachy") don't count as naming the artist."""
    llm = _llm_with_items(("The Walkmen", "The Rat", [("caption", "The Rat")]))
    result = extract(
        description=text, track="Some Song", artists=[artist],
        uploader="differentuser", llm_fn=llm,
    )
    assert [i.title for i in result.items] == ["The Rat"]


def test_extract_does_not_add_creator_audio_track_even_if_artist_named():
    """Creator audio is never added, even if the creator's name is mentioned."""
    llm = _llm_with_items(("someuser", "", [("caption", "someuser")]))
    result = extract(
        description="x", track="original sound", artists=["someuser"],
        uploader="someuser", llm_fn=llm,
    )
    assert [i.title for i in result.items] == [""]


def test_extract_keeps_item_with_track_and_transcript_evidence():
    """A song backed by the voiceover as well as the track is kept."""
    result = extract(
        description="five songs", track="Fade Into You", artists=["Mazzy Star"],
        uploader="differentuser",
        llm_fn=_llm_with_items(
            ("The Walkmen", "The Rat", [("transcript", "The Rat by The Walkmen")]),
            ("Mazzy Star", "Fade Into You",
             [("track", "Fade Into You"), ("transcript", "Fade Into You by Mazzy Star")]),
        ),
    )
    assert [i.title for i in result.items] == ["The Rat", "Fade Into You"]


def test_extract_prompt_does_not_call_track_reliable():
    """Tripwire: the prompt must warn the attached track is often background music."""
    seen: list[str] = []
    extract(description="x", track="t", artists=[], llm_fn=lambda p: seen.append(p) or _fake_llm_empty(p))
    assert "highly reliable" not in seen[0]
    assert "background music" in seen[0]


# ---------------------------------------------------------------------------
# ExtractionError — hardened subprocess and bad JSON
# ---------------------------------------------------------------------------

def test_claude_subprocess_timeout_raises_extraction_error():
    """A Claude timeout becomes an ExtractionError (the video is marked error, not a crash)."""
    with patch("fme.extract.subprocess.run", side_effect=subprocess.TimeoutExpired("claude", 60)):
        with pytest.raises(ExtractionError):
            _claude_subprocess("prompt")


def test_claude_subprocess_nonzero_exit_raises_extraction_error():
    """A failed Claude call becomes an ExtractionError."""
    mock_result = MagicMock()
    mock_result.returncode = 1
    mock_result.stderr = "some error"
    with patch("fme.extract.subprocess.run", return_value=mock_result):
        with pytest.raises(ExtractionError):
            _claude_subprocess("prompt")


def test_extract_bad_json_raises_extraction_error():
    """A non-JSON reply from the LLM becomes an ExtractionError."""
    with pytest.raises(ExtractionError):
        extract(
            description="test",
            track="track",
            artists=[],
            llm_fn=lambda p: "this is not json",
        )


def test_extract_model_is_passed_to_subprocess():
    """The --model flag reaches the subprocess args; prompt goes via stdin."""
    captured = {}

    def fake_run(args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        m = MagicMock()
        m.returncode = 0
        m.stdout = '{"video_type": "not_music_rec", "items": []}'
        return m

    with patch("fme.extract.subprocess.run", fake_run):
        extract(description="x", track="", artists=[], model="claude-haiku-4-5-20251001")

    assert "--model" in captured["args"]
    assert "claude-haiku-4-5-20251001" in captured["args"]
    # prompt must arrive via stdin, not as a positional argv element
    assert captured["kwargs"].get("input") is not None
    assert not any(a.startswith("{") for a in captured["args"])


# ---------------------------------------------------------------------------
# Creator-audio items dropped from LLM output
# ---------------------------------------------------------------------------

def _llm_returning(items: list[dict]):
    import json

    def fn(_prompt: str) -> str:
        return json.dumps({"video_type": "song_list", "items": items})

    return fn


def _item(kind: str, artist: str, title: str) -> dict:
    return {
        "kind": kind, "artist": artist, "title": title,
        "evidence": [{"source": "caption", "quote": "x"}], "confidence": 0.9,
    }


def test_extract_drops_original_sound_songs():
    """Songs titled "original sound" are dropped from the LLM's list."""
    items = [
        _item("song", "Daily_Music231", "original sound"),
        _item("song", "BAILEE", "Original Sound - BAILEE"),
        _item("song", "Moby Grape", "Omaha"),
    ]
    result = extract("d", "", [], llm_fn=_llm_returning(items))

    assert [i.title for i in result.items] == ["Omaha"]


def test_extract_keeps_artist_items_with_empty_title():
    """Artist and album recommendations aren't dropped just because they have no song title."""
    items = [_item("artist", "Moby Grape", ""), _item("album", "Beach House", "Depression Cherry")]
    result = extract("d", "", [], llm_fn=_llm_returning(items))

    assert [i.kind for i in result.items] == ["artist", "album"]


def test_extract_coerces_null_title_and_artist_to_empty_string():
    """Claude returns "title": null for artist items; that must not fail the whole video."""
    items = [
        {"kind": "artist", "artist": "Bebu Silvetti", "title": None,
         "evidence": [{"source": "transcript", "quote": "x"}], "confidence": 0.9},
        {"kind": "song", "artist": None, "title": "Hands Tied",
         "evidence": [{"source": "transcript", "quote": "x"}], "confidence": 0.9},
    ]

    result = extract("d", "", [], llm_fn=_llm_returning(items))

    assert [(i.artist, i.title) for i in result.items] == [("Bebu Silvetti", ""), ("", "Hands Tied")]
