"""Tests for the evidence pipeline: AgyProvider and download_video, with in-memory fakes."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from fme.evidence import AgyProvider, Evidence, NoVideoStreamError, download_video


# ---------------------------------------------------------------------------
# Evidence model
# ---------------------------------------------------------------------------

def test_evidence_defaults():
    ev = Evidence(provider="agy")
    assert ev.transcript == ""
    assert ev.onscreen == ""
    assert ev.errors == []


# ---------------------------------------------------------------------------
# AgyProvider.gather
# ---------------------------------------------------------------------------

def _envelope(response, status: str = "SUCCESS") -> str:
    return json.dumps({"conversation_id": "c1", "status": status, "response": response})


class _FakeRun:
    """Stands in for subprocess.run; records the call."""

    def __init__(self, stdout: str = "", returncode: int = 0, stderr: str = "", raises=None) -> None:
        self.result = SimpleNamespace(stdout=stdout, returncode=returncode, stderr=stderr)
        self.raises = raises
        self.calls: list[tuple[list[str], dict]] = []

    def __call__(self, cmd, **kwargs):
        self.calls.append((cmd, kwargs))
        if self.raises:
            raise self.raises
        return self.result


def _gather(run: _FakeRun, tmp_path: Path, hints: str = "", **provider_kwargs) -> Evidence:
    video = tmp_path / "123.mp4"
    return AgyProvider(_run=run, **provider_kwargs).gather(video, hints)


def test_agy_happy_path_parses_spoken_and_onscreen(tmp_path):
    run = _FakeRun(_envelope(json.dumps({"spoken": "hi there", "onscreen": "1. Omaha - Moby Grape"})))

    ev = _gather(run, tmp_path)

    assert ev.provider == "agy"
    assert ev.transcript == "hi there"
    assert ev.onscreen == "1. Omaha - Moby Grape"
    assert ev.errors == []


def test_agy_runs_headless_in_video_dir_with_file_ref_and_hints(tmp_path):
    run = _FakeRun(_envelope(json.dumps({"spoken": "", "onscreen": ""})))

    _gather(run, tmp_path, hints="Moby Grape Omaha caption", timeout_s=99)

    cmd, kwargs = run.calls[0]
    assert cmd[0] == "agy"
    assert cmd[cmd.index("--output-format") + 1] == "json"
    prompt = cmd[cmd.index("-p") + 1]
    assert "@123.mp4" in prompt
    assert "Moby Grape Omaha caption" in prompt
    assert kwargs["cwd"] == tmp_path
    assert kwargs["timeout"] >= 99
    assert "--model" not in cmd


def test_agy_passes_model_and_command_when_configured(tmp_path):
    run = _FakeRun(_envelope(json.dumps({"spoken": "", "onscreen": ""})))

    _gather(run, tmp_path, model="some-model", command="/opt/bin/agy")

    cmd, _ = run.calls[0]
    assert cmd[0] == "/opt/bin/agy"
    assert cmd[cmd.index("--model") + 1] == "some-model"


def test_agy_strips_code_fences_from_response(tmp_path):
    fenced = '```json\n{"spoken": "s", "onscreen": "o"}\n```'

    ev = _gather(_FakeRun(_envelope(fenced)), tmp_path)

    assert (ev.transcript, ev.onscreen, ev.errors) == ("s", "o", [])


def test_agy_joins_onscreen_list(tmp_path):
    resp = json.dumps({"spoken": "", "onscreen": ["Omaha", "Moby Grape"]})

    ev = _gather(_FakeRun(_envelope(resp)), tmp_path)

    assert ev.onscreen == "Omaha\nMoby Grape"


@pytest.mark.parametrize("run, expect", [
    (_FakeRun(returncode=1, stderr="quota exhausted"), "quota exhausted"),
    (_FakeRun(raises=subprocess.TimeoutExpired("agy", 5)), "timed out"),
    (_FakeRun(raises=FileNotFoundError("agy")), "not found"),
    (_FakeRun(stdout="not json at all"), "unparseable"),
    (_FakeRun(stdout=_envelope("whatever", status="ERROR")), "ERROR"),
    (_FakeRun(stdout=_envelope("I could not watch that")), "unparseable"),
])
def test_agy_failures_are_captured_in_errors_not_raised(run, expect, tmp_path):
    ev = _gather(run, tmp_path)

    assert ev.transcript == "" and ev.onscreen == ""
    assert len(ev.errors) == 1 and expect in ev.errors[0]


# ---------------------------------------------------------------------------
# download_video
# ---------------------------------------------------------------------------

def _fake_ydl(info: dict, seen_opts: dict):
    class FakeYDL:
        def __init__(self, opts):
            seen_opts.update(opts)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_info(self, url, download=True):
            return info

    return FakeYDL


def test_download_video_requests_format_with_video_and_audio(tmp_path):
    seen: dict = {}
    info = {"id": "1", "requested_downloads": [{"filepath": str(tmp_path / "1.mp4"), "vcodec": "h264"}]}

    path = download_video("u", tmp_path, ydl_class=_fake_ydl(info, seen))

    assert path == tmp_path / "1.mp4"
    assert seen["format"] == (
        "best[height<=720][vcodec!=none][acodec!=none]/best[vcodec!=none][acodec!=none]"
    )


def test_download_video_raises_when_result_has_no_video_stream(tmp_path):
    info = {"id": "1", "requested_downloads": [{"filepath": str(tmp_path / "1.m4a"), "vcodec": "none"}]}

    with pytest.raises(NoVideoStreamError):
        download_video("u", tmp_path, ydl_class=_fake_ydl(info, {}))


def test_download_video_maps_format_not_available_to_no_video_stream(tmp_path):
    class BoomYDL:
        def __init__(self, opts): ...
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def extract_info(self, url, download=True):
            raise RuntimeError("ERROR: [TikTok] 1: Requested format is not available. Use --list-formats")

    with pytest.raises(NoVideoStreamError):
        download_video("u", tmp_path, ydl_class=BoomYDL)


def test_download_video_other_errors_propagate_unchanged(tmp_path):
    class BoomYDL:
        def __init__(self, opts): ...
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def extract_info(self, url, download=True):
            raise RuntimeError("HTTP Error 503")

    with pytest.raises(RuntimeError, match="503"):
        download_video("u", tmp_path, ydl_class=BoomYDL)
