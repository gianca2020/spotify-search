"""Unit tests for rules / resolve logic."""
from fme.extract import EvidenceItem, ExtractionItem, ExtractionResult
from fme.rules import TrackQuery, resolve

_BASE_CONFIG = {
    "rules": {
        "album": "top_n",
        "album_n": 2,
        "artist": "top_track",
        "cover": "original",
        "not_music_rec": "skip",
    }
}


def _result(*items: ExtractionItem, video_type: str = "song_feature") -> ExtractionResult:
    return ExtractionResult(video_type=video_type, items=list(items))


def _item(kind="song", artist="A", title="T", is_cover=False, original_artist=None, confidence=0.9):
    return ExtractionItem(
        kind=kind,
        artist=artist,
        title=title,
        is_cover=is_cover,
        original_artist=original_artist,
        evidence=[EvidenceItem(source="caption", quote="some quote")],
        confidence=confidence,
    )


# ---------------------------------------------------------------------------

def test_resolve_song_passthrough():
    """A plain song recommendation becomes one Spotify search with the same title and artist."""
    result = _result(_item(kind="song", artist="Mazzy Star", title="Fade Into You"))
    queries = resolve(result, _BASE_CONFIG)
    assert len(queries) == 1
    assert queries[0].title == "Fade Into You"
    assert queries[0].artist == "Mazzy Star"
    assert queries[0].kind == "song"


def test_resolve_cover_uses_original_artist():
    """With cover = "original", a cover is searched under the original artist."""
    result = _result(_item(kind="song", artist="Some Cover Artist", title="The Rat", is_cover=True, original_artist="The Walkmen"))
    queries = resolve(result, _BASE_CONFIG)
    assert len(queries) == 1
    assert queries[0].artist == "The Walkmen"


def test_resolve_not_music_rec_skipped():
    """Videos the LLM says aren't music recommendations produce no searches."""
    result = _result(video_type="not_music_rec")
    queries = resolve(result, _BASE_CONFIG)
    assert queries == []


def test_resolve_low_confidence_items_dropped():
    """Items the LLM is unsure about (confidence 0.1) are dropped before searching."""
    result = _result(
        _item(kind="song", confidence=0.9),
        _item(kind="song", confidence=0.1),
    )
    queries = resolve(result, _BASE_CONFIG)
    assert len(queries) == 1


def test_resolve_album_top_n_gives_n_from_config():
    """With album = "top_n", an album recommendation asks for album_n tracks (2 here)."""
    result = _result(_item(kind="album", artist="Radiohead", title="In Rainbows"))
    queries = resolve(result, _BASE_CONFIG)
    assert len(queries) == 1
    assert queries[0].kind == "album"
    assert queries[0].n == 2  # album_n from _BASE_CONFIG


def test_resolve_artist_top_track_gives_n_1():
    """With artist = "top_track", an artist recommendation asks for 1 track."""
    result = _result(_item(kind="artist", artist="Radiohead", title=""))
    queries = resolve(result, _BASE_CONFIG)
    assert len(queries) == 1
    assert queries[0].kind == "artist"
    assert queries[0].n == 1


def test_resolve_album_skip_drops_query():
    """With album = "skip", album recommendations are ignored."""
    cfg = {**_BASE_CONFIG, "rules": {**_BASE_CONFIG["rules"], "album": "skip"}}
    result = _result(_item(kind="album", artist="Radiohead", title="In Rainbows"))
    queries = resolve(result, cfg)
    assert queries == []


def test_resolve_artist_skip_drops_query():
    """With artist = "skip", artist recommendations are ignored."""
    cfg = {**_BASE_CONFIG, "rules": {**_BASE_CONFIG["rules"], "artist": "skip"}}
    result = _result(_item(kind="artist", artist="Radiohead", title=""))
    queries = resolve(result, cfg)
    assert queries == []


def test_resolve_album_review_marks_for_review():
    """With album = "review", albums go to the report's review list instead of the playlist."""
    cfg = {**_BASE_CONFIG, "rules": {**_BASE_CONFIG["rules"], "album": "review"}}
    result = _result(_item(kind="album", artist="Radiohead", title="In Rainbows"))
    queries = resolve(result, cfg)
    assert len(queries) == 1
    assert queries[0].for_review is True


def test_resolve_artist_review_marks_for_review():
    """With artist = "review", artists go to the report's review list instead of the playlist."""
    cfg = {**_BASE_CONFIG, "rules": {**_BASE_CONFIG["rules"], "artist": "review"}}
    result = _result(_item(kind="artist", artist="Radiohead", title=""))
    queries = resolve(result, cfg)
    assert len(queries) == 1
    assert queries[0].for_review is True


def test_resolve_album_full_gives_n_none():
    """With album = "full", the whole album is requested (n is None = no limit)."""
    cfg = {**_BASE_CONFIG, "rules": {**_BASE_CONFIG["rules"], "album": "full"}}
    result = _result(_item(kind="album", artist="Radiohead", title="In Rainbows"))
    queries = resolve(result, cfg)
    assert len(queries) == 1
    assert queries[0].n is None


def test_resolve_attaches_item_evidence_to_each_query():
    """Each search keeps its own quotes, so the report shows where each song came from."""
    from fme.extract import EvidenceItem, ExtractionItem, ExtractionResult
    from fme.rules import resolve

    def item(title, quote):
        return ExtractionItem(kind="song", artist="A", title=title, confidence=0.9,
                              evidence=[EvidenceItem(source="transcript", quote=quote)])

    result = ExtractionResult(video_type="song_list", items=[item("One", "q1"), item("Two", "q2")])

    q1, q2 = resolve(result, {})

    assert [e.quote for e in q1.evidence] == ["q1"]
    assert [e.quote for e in q2.evidence] == ["q2"]
