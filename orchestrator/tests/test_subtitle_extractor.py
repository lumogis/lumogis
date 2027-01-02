# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Subtitle and transcript extractor (.srt, .vtt): spoken text only."""

from __future__ import annotations

import config


def _srt_sample() -> str:
    return (
        "1\n"
        "00:00:01,000 --> 00:00:04,000\n"
        "Welcome to the lesson.\n"
        "\n"
        "2\n"
        "00:00:05,000 --> 00:00:09,000\n"
        "<i>This is the first line</i>\n"
        "and this is the second line of the same cue.\n"
        "\n"
        "3\n"
        "00:00:10,000 --> 00:00:12,000\n"
        "and this is the second line of the same cue.\n"
        "A brand new line.\n"
    )


def _vtt_sample() -> str:
    return (
        "WEBVTT\n"
        "\n"
        "NOTE This file was made for testing.\n"
        "Do not show this note.\n"
        "\n"
        "00:00:01.000 --> 00:00:04.000\n"
        "<v Alice>Good morning, everyone.</v>\n"
        "\n"
        "00:00:05.000 --> 00:00:08.000\n"
        "We will <b>cover</b> the basics today.\n"
        "Bring your notes.\n"
    )


def test_srt_returns_spoken_text_only(tmp_path):
    from adapters import subtitle_extractor

    path = tmp_path / "talk.srt"
    path.write_text(_srt_sample(), encoding="utf-8")
    text = subtitle_extractor.extract_subtitle(str(path))
    assert text == (
        "Welcome to the lesson.\n"
        "This is the first line and this is the second line of the same cue.\n"
        "A brand new line."
    )
    assert "00:00" not in text
    assert "-->" not in text


def test_vtt_drops_header_note_and_tags(tmp_path):
    from adapters import subtitle_extractor

    path = tmp_path / "talk.vtt"
    path.write_text(_vtt_sample(), encoding="utf-8")
    text = subtitle_extractor.extract_subtitle(str(path))
    assert text == (
        "Alice: Good morning, everyone.\nWe will cover the basics today. Bring your notes."
    )
    assert "WEBVTT" not in text
    assert "NOTE" not in text
    assert "Do not show this note" not in text
    assert "00:00" not in text
    assert "<" not in text and ">" not in text


def test_repeated_line_across_cues_kept_once(tmp_path):
    from adapters import subtitle_extractor

    path = tmp_path / "repeat.srt"
    path.write_text(
        "1\n00:00:01,000 --> 00:00:03,000\nSame line here.\n\n"
        "2\n00:00:04,000 --> 00:00:06,000\nSame line here.\nSecond line.\n",
        encoding="utf-8",
    )
    assert subtitle_extractor.extract_subtitle(str(path)) == ("Same line here.\nSecond line.")


def test_empty_subtitle_file_extracts_to_empty_string(tmp_path):
    from adapters import subtitle_extractor

    path = tmp_path / "empty.vtt"
    path.write_text("WEBVTT\n", encoding="utf-8")
    assert subtitle_extractor.extract_subtitle(str(path)) == ""


def test_subtitle_extractor_registered_for_srt_and_vtt():
    from adapters import subtitle_extractor  # noqa: F401 - import registers the extractor

    # The decorator writes straight into the registry; get_extractors() takes
    # a snapshot on first call, so assert on the registry itself.
    assert config._extractor_registry[".srt"] is subtitle_extractor.extract_subtitle
    assert config._extractor_registry[".vtt"] is subtitle_extractor.extract_subtitle
