"""Tests for timed sentences from word intervals and dictation cleanup."""

from __future__ import annotations

from typing import Any

import pytest

from apps.harness.voice.transcript import (
    compact_text,
    normalize_edited_dictation,
    without_silent_segments,
    word_sentences,
)


def _word(word: object, start: object, end: object) -> dict[str, object]:
    return {"word": word, "start": start, "end": end}


def _segment(text: str, start: float, end: float, **extra: float) -> dict[str, Any]:
    return {"text": text, "start": start, "end": end, **extra}


def _timed(
    text: str, words: object, duration_ms: int = 5000
) -> list[tuple[int, int, str, str]]:
    return [
        (item.start_ms, item.end_ms, item.text, item.raw_text)
        for item in word_sentences(text, words, duration_ms)
    ]


def test_compact_text_ignores_case_punctuation_whitespace_and_underscores() -> None:
    assert compact_text(" Hello, World_! ") == "helloworld"
    assert compact_text("Straße") == "strasse"
    assert compact_text("...") == ""


def test_word_sentences_cut_at_text_punctuation_that_ends_a_word() -> None:
    words = [
        _word("Hi", 0.1, 0.2),
        _word("there", 0.3, 0.5),
        _word("Go", 1.0, 1.2),
        _word("now", 1.3, 1.6),
    ]
    assert _timed("Hi there. Go now", words) == [
        (100, 500, "Hi there.", "Hi there."),
        (1000, 1600, "Go now", "Go now"),
    ]


def test_word_sentences_keep_closing_quotes_and_cjk_punctuation() -> None:
    quoted = [_word("He", 0, 0.1), _word("said", 0.2, 0.3), _word("Yes", 0.5, 0.6)]
    assert [item[2] for item in _timed('He said." Yes', quoted)] == [
        'He said."',
        "Yes",
    ]
    cjk = [_word("你好", 0, 0.4), _word("再见", 0.5, 0.9)]
    assert [item[2] for item in _timed("你好。再见", cjk)] == ["你好。", "再见"]


def test_word_sentences_ignore_punctuation_inside_a_word() -> None:
    words = [_word("Version", 0, 0.3), _word("2.5", 0.4, 0.6), _word("works", 0.7, 1)]
    assert [item[2] for item in _timed("Version 2.5 works", words)] == [
        "Version 2.5 works"
    ]


def test_word_sentences_fall_back_to_word_punctuation_when_text_has_none() -> None:
    words = [_word("One.", 0, 0.2), _word("Two", 0.5, 0.7)]
    assert [item[:3] for item in _timed("One Two", words)] == [
        (0, 200, "One"),
        (500, 700, "Two"),
    ]


def test_word_sentences_skip_punctuation_only_words_and_keep_expanding_folds() -> None:
    words = [_word("Straße", 0, 0.4), _word(",", 0.4, 0.4), _word("gut.", 0.5, 0.9)]
    assert [item[:3] for item in _timed("Straße, gut.", words)] == [
        (0, 900, "Straße, gut.")
    ]


@pytest.mark.parametrize(
    "words",
    [
        [],
        "not a list",
        [_word("Hello", 0, 0.4)],
        [_word("Hello", 0.2, 0.3), _word("there", 0.1, 0.4)],
        [_word("Hello", 0, 0.5), _word("there", 0.1, 0.3)],
        [_word("Hello", 0, 0.5), _word("there", 0.6, 0.4)],
        [_word("Hello", 0, 0.5), _word("there", 0.6, 6)],
        [_word("Hello", 0, 0.5), _word("there", "x", 1)],
        [_word("Hello", 0, 0.5), _word(3, 0.6, 1)],
        [_word("Hello", 0, 0.5), {"word": "there", "start": 0.6}],
        [_word("Hello", 0, 0.5), _word("there", 0.6, 1e400)],
        [_word("Hello", 0, 0.5), "there"],
    ],
)
def test_word_sentences_refuse_invalid_or_partial_words(words: object) -> None:
    assert word_sentences("Hello there", words, 5000) == []


def test_word_sentences_refuse_more_words_or_sentences_than_bounded() -> None:
    many = [_word("a", 0, 0)] * 12_001
    assert word_sentences("a" * 12_001, many, 5000) == []
    sentences = [_word("a.", 0, 0)] * 3001
    assert word_sentences(" ".join(["a."] * 3001), sentences, 5000) == []
    allowed = [_word("a.", 0, 0)] * 3000
    assert len(word_sentences(" ".join(["a."] * 3000), allowed, 5000)) == 3000


def _silence_case(probability: float, logprob: float) -> dict[str, Any]:
    return {
        "text": "Thanks. Change this.",
        "segments": [
            _segment("Thanks.", 0, 1, no_speech_prob=probability, avg_logprob=logprob),
            _segment("Change this.", 2, 3, no_speech_prob=0.01, avg_logprob=-0.1),
        ],
        "words": [
            _word("Thanks.", 0.2, 0.6),
            _word("Change", 2.1, 2.3),
            _word("this.", 2.4, 2.8),
        ],
    }


def test_silent_segments_and_their_words_are_dropped() -> None:
    raw = _silence_case(0.9, -1.5)
    result = without_silent_segments(raw)
    assert result["text"] == "Change this."
    assert [item["text"] for item in result["segments"]] == ["Change this."]
    assert [item["word"] for item in result["words"]] == ["Change", "this."]
    assert raw["text"] == "Thanks. Change this."
    assert len(raw["segments"]) == 2


@pytest.mark.parametrize(
    ("probability", "logprob"), [(0.6, -2), (0.9, -1), (1.1, -2), (0.2, -3)]
)
def test_only_confident_non_speech_counts_as_silence(
    probability: float, logprob: float
) -> None:
    raw = _silence_case(probability, logprob)
    assert without_silent_segments(raw) is raw


def test_silence_without_words_keeps_no_word_list() -> None:
    raw = _silence_case(0.9, -2)
    del raw["words"]
    assert "words" not in without_silent_segments(raw)


@pytest.mark.parametrize(
    "raw",
    [
        {"text": "x"},
        {"text": "x", "segments": []},
        {"text": "x", "segments": "nope"},
        {"text": "x", "segments": [_segment("x", 0, 1)] * 3001},
        {"text": "other text", "segments": [_segment("x", 0, 1, no_speech_prob=1)]},
        {"segments": [_segment("x", 0, 1, no_speech_prob=0.9, avg_logprob=-2)]},
        {"text": "x", "segments": [{"text": "x", "start": 0}]},
        {
            "text": "x",
            "segments": [_segment("x", 2, 1, no_speech_prob=0.9, avg_logprob=-2)],
        },
        {
            "text": "x",
            "segments": [
                _segment("x", 0, float("nan"), no_speech_prob=0.9, avg_logprob=-2)
            ],
        },
        {"text": "x", "segments": [{"text": "x", "start": "a", "end": 1}]},
    ],
)
def test_incomplete_or_invalid_segment_metadata_is_kept(raw: dict[str, Any]) -> None:
    assert without_silent_segments(raw) is raw


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("ähm, Deploy now", "Deploy now"),
        ("Uh... uhm, `make`", "`make`"),
        ("ERM … fix it", "fix it"),
        ("  ehm  ", ""),
        ("um, ich gehe um acht", "um, ich gehe um acht"),
        ("Uhmm nope", "Uhmm nope"),
        ('"uh, quoted"', '"uh, quoted"'),
        ("uhwhat", "uhwhat"),
        ("Fix the uh, button", "Fix the uh, button"),
    ],
)
def test_normalize_edited_dictation_strips_only_leading_hesitation(
    text: str, expected: str
) -> None:
    assert normalize_edited_dictation(text) == expected
