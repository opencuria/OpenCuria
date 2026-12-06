"""Transcript text from measured word intervals, and edited-dictation cleanup.

Sentences are reconstructed from measured word intervals; model-edited
dictation gets a conservative final normalization.
"""

from __future__ import annotations

import math
import re
from typing import Any

from apps.harness.json_types import is_array

from .schemas import VoiceSegmentOut

#: Sentence punctuation (ASCII, CJK) with closing quotes and brackets.
_SENTENCE_END = re.compile(
    r"""[.!?]+["'\u201d\u2019\u00bb)\]]*(?=\s|$)"""
    r"""|[\u3002\uff01\uff1f]+["'\u201d\u2019\u00bb)\]]*"""
)

#: A measured word: its text, normalized text, start and end in milliseconds.
_Word = tuple[str, str, int, int]


def compact_text(value: str) -> str:
    """Compare transcript coverage while ignoring punctuation and whitespace."""
    return re.sub(r"[\W_]+", "", value).casefold()


def without_silent_segments(raw: dict[str, Any]) -> dict[str, Any]:
    """Honor explicit non-speech confidence without guessing from repeated text.

    Whisper's own silence test requires both high no-speech probability and low
    average token probability. Only apply it to complete segment metadata, so a
    partial provider response cannot accidentally discard unaligned speech.
    """
    items = raw.get("segments")
    if not is_array(items) or not items or len(items) > 3000:
        return raw
    try:
        speech = _without_silence(raw, items)
    except (KeyError, TypeError, ValueError, OverflowError):
        return raw
    return raw if speech is None else speech


def _without_silence(raw: dict[str, Any], items: list[Any]) -> dict[str, Any] | None:
    """Return *raw* without its silent segments, or None to keep it as is."""
    if compact_text(" ".join(item["text"] for item in items)) != compact_text(
        raw["text"]
    ):
        return None
    silent: list[tuple[float, float]] = []
    kept: list[Any] = []
    for item in items:
        probability = float(item.get("no_speech_prob", 0))
        logprob = float(item.get("avg_logprob", 0))
        start, end = float(item["start"]), float(item["end"])
        if (
            not all(
                math.isfinite(value) for value in (probability, logprob, start, end)
            )
            or not 0 <= start <= end
        ):
            return None
        if 0.6 < probability <= 1 and logprob < -1:
            silent.append((start, end))
        else:
            kept.append(item)
    if not silent:
        return None
    result = {
        **raw,
        "text": " ".join(item["text"].strip() for item in kept),
        "segments": kept,
    }
    words = raw.get("words")
    if is_array(words):
        result["words"] = [
            item
            for item in words
            if not any(
                start <= (float(item["start"]) + float(item["end"])) / 2 <= end
                for start, end in silent
            )
        ]
    return result


def word_sentences(text: str, items: object, duration_ms: int) -> list[VoiceSegmentOut]:
    """Use sentence punctuation only where it coincides with a measured word end.

    Prefer punctuation from the complete transcript; some providers omit it in
    their word array. Word punctuation is a fallback when the full text has none.
    Invalid or partial metadata yields no result so callers retain phrase timing
    or the complete untimed transcript. No time is interpolated from text length.
    """
    if not is_array(items) or not items or len(items) > 12_000:
        return []
    try:
        words = _measured_words(items, duration_ms)
        if not words or "".join(word[1] for word in words) != compact_text(text):
            return []
        segments = _sentence_segments(text, words)
    except (KeyError, TypeError, ValueError, OverflowError):
        return []
    return segments if len(segments) <= 3000 else []


def _measured_words(items: list[Any], duration_ms: int) -> list[_Word]:
    """Return the words with valid, ordered intervals, or none at all."""
    words: list[_Word] = []
    last_start = last_end = 0
    for item in items:
        value = item["word"]
        if not isinstance(value, str):
            return []
        start, end = float(item["start"]), float(item["end"])
        if (
            not math.isfinite(start)
            or not math.isfinite(end)
            or not 0 <= start <= end <= duration_ms / 1000
        ):
            return []
        start_ms, end_ms = round(start * 1000), round(end * 1000)
        if start_ms < last_start or end_ms < last_end:
            return []
        last_start, last_end = start_ms, end_ms
        normalized = compact_text(value)
        if normalized:
            words.append((value, normalized, start_ms, end_ms))
    return words


def _sentence_boundaries(text: str, words: list[_Word]) -> dict[int, int]:
    """Map normalized character counts that end a sentence to source offsets."""
    # Store the source character offset for every normalized character. This
    # also handles case folding that expands one character, e.g. ß -> ss.
    source_ends: list[int] = []
    for index, char in enumerate(text):
        source_ends.extend([index + 1] * len(compact_text(char)))
    boundaries = {
        len(compact_text(text[: match.end()])): match.end()
        for match in _SENTENCE_END.finditer(text)
    }
    if not boundaries:
        count = 0
        for value, normalized, _, _ in words:
            count += len(normalized)
            if _SENTENCE_END.search(value):
                boundaries[count] = source_ends[count - 1]
    boundaries[len(source_ends)] = len(text)
    return boundaries


def _sentence_segments(text: str, words: list[_Word]) -> list[VoiceSegmentOut]:
    """Cut *text* into timed sentences at the boundaries that end a word."""
    boundaries = _sentence_boundaries(text, words)
    result: list[VoiceSegmentOut] = []
    count = source_start = 0
    sentence_start = words[0][2]
    for index, (_, normalized, _, end_ms) in enumerate(words):
        count += len(normalized)
        source_end = boundaries.get(count)
        if source_end is None:
            continue
        phrase = text[source_start:source_end].strip()
        result.append(
            VoiceSegmentOut(
                start_ms=sentence_start, end_ms=end_ms, text=phrase, raw_text=phrase
            )
        )
        source_start = source_end
        if index + 1 < len(words):
            sentence_start = words[index + 1][2]
    return result


# Restrict this fallback to isolated hesitation at the start of prose. Quotes,
# backticks and ordinary words deliberately cannot match. In particular, "um"
# is a meaningful German preposition and must not be stripped as an English filler.
_LEADING_HESITATION = re.compile(
    r"^(?:ähm?|ehm|uhm?|erm)(?:\s*(?:[,…]+|\.{2,})\s*|\s*$)",
    flags=re.IGNORECASE,
)


def normalize_edited_dictation(text: str) -> str:
    """Remove unmistakable leading hesitation while preserving quoted literals.

    The editing model handles contextual cleanup and punctuation. This small
    fallback catches an isolated leading hesitation it occasionally leaves in
    otherwise edited prose, without deleting words from quotations, code or
    sentences that discuss a filler word. Keep the remaining casing, since the
    first substantive token may be a case-sensitive command or identifier.
    """
    result = text.strip()
    while match := _LEADING_HESITATION.match(result):
        result = result[match.end() :].lstrip()
    return result
