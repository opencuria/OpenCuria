"""Transcript text: sentence reconstruction from measured word intervals and
conservative final normalization of model-edited dictation.
"""

from __future__ import annotations

import math
import re
from typing import Any

from .schemas import VoiceSegment

_SENTENCE_END = re.compile(r"""[.!?]+["'”’»)\]]*(?=\s|$)|[。！？]+["'”’»)\]]*""")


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
    if not isinstance(items, list) or not items or len(items) > 3000:
        return raw
    try:
        if compact_text(" ".join(item["text"] for item in items)) != compact_text(
            raw["text"]
        ):
            return raw
        silent = []
        kept = []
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
                return raw
            if 0.6 < probability <= 1 and logprob < -1:
                silent.append((start, end))
            else:
                kept.append(item)
        if not silent:
            return raw
        result = {
            **raw,
            "text": " ".join(item["text"].strip() for item in kept),
            "segments": kept,
        }
        words = raw.get("words")
        if isinstance(words, list):
            result["words"] = [
                item
                for item in words
                if not any(
                    start <= (float(item["start"]) + float(item["end"])) / 2 <= end
                    for start, end in silent
                )
            ]
        return result
    except (KeyError, TypeError, ValueError, OverflowError):
        return raw


def word_sentences(text: str, items: Any, duration_ms: int) -> list[VoiceSegment]:
    """Use sentence punctuation only where it coincides with a measured word end.

    Prefer punctuation from the complete transcript; some providers omit it in
    their word array. Word punctuation is a fallback when the full text has none.
    Invalid or partial metadata yields no result so callers retain phrase timing
    or the complete untimed transcript. No time is interpolated from text length.
    """
    if not isinstance(items, list) or not items or len(items) > 12_000:
        return []
    try:
        words = []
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
        if not words or "".join(word[1] for word in words) != compact_text(text):
            return []

        # Store the source character offset for every normalized character. This
        # also handles case folding that expands one character, e.g. ß -> ss.
        source_ends = []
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
        result = []
        count = source_start = 0
        sentence_start = words[0][2]
        for index, (_, normalized, _, end_ms) in enumerate(words):
            count += len(normalized)
            source_end = boundaries.get(count)
            if source_end is None:
                continue
            phrase = text[source_start:source_end].strip()
            result.append(
                VoiceSegment(
                    start_ms=sentence_start, end_ms=end_ms, text=phrase, raw_text=phrase
                )
            )
            if len(result) > 3000:
                return []
            source_start = source_end
            if index + 1 < len(words):
                sentence_start = words[index + 1][2]
        return result
    except (KeyError, TypeError, ValueError, OverflowError):
        return []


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
