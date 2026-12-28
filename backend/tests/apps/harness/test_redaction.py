"""Secret redaction of text and streamed chunks."""

from __future__ import annotations

import time

import pytest

from apps.harness.redaction import StreamingRedactor, redact_text


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("ANTHROPIC_API_KEY=secret-value", "ANTHROPIC_API_KEY=[redacted]"),
        ("CLAUDE_CODE_OAUTH_TOKEN=secret-value", "CLAUDE_CODE_OAUTH_TOKEN=[redacted]"),
        ("MY_SECRET: 'quoted value'", "MY_SECRET: [redacted]"),
        ("Authorization: Bearer opaque-value", "Authorization: Bearer [redacted]"),
        ("token=opaque-value", "token=[redacted]"),
        (
            "export ANTHROPIC_API_KEY='secret value'",
            "export ANTHROPIC_API_KEY=[redacted]",
        ),
    ],
)
def test_secret_assignment_names_are_redacted(raw: str, expected: str) -> None:
    assert redact_text(raw) == expected


def test_known_secret_redaction_survives_every_two_chunk_split() -> None:
    secret = "sk-ant-auth-fixture-0123456789abcdefghijklmnopqrstuv"
    text = f"Safe prefix: {secret} : safe suffix"
    for offset in range(1, len(secret)):
        redactor = StreamingRedactor([secret])
        output = "".join(
            (
                redactor.push(text[: len("Safe prefix: ") + offset]),
                redactor.push(text[len("Safe prefix: ") + offset :]),
                redactor.finish(),
            )
        )
        assert secret not in output
        assert output == "Safe prefix: [redacted] : safe suffix"


def test_known_secret_redaction_survives_single_character_chunks() -> None:
    secret = "sk-ant-single-character-fixture-abcdef0123456789"
    text = f"Before {secret} after"
    redactor = StreamingRedactor([secret])
    output = "".join(redactor.push(char) for char in text)
    output += redactor.push("")
    output += redactor.finish()
    assert secret not in output
    assert output == "Before [redacted] after"


def test_known_secret_redaction_handles_empty_chunks_and_adjacent_matches() -> None:
    secret = "anthropic-api-key-fixture-value-0123456789"
    redactor = StreamingRedactor([secret])
    output = redactor.push("Before " + secret[:1])
    output += redactor.push("")
    output += redactor.push(secret[1:] + " " + secret)
    output += redactor.push(" after")
    output += redactor.finish()
    assert secret not in output
    assert output == "Before [redacted] [redacted] after"


def test_streaming_assignment_redaction_handles_every_key_and_value_split() -> None:
    text = "safe ANTHROPIC_API_KEY=split-fixture-secret more safe text"
    expected = "safe ANTHROPIC_API_KEY=[redacted] more safe text"
    for offset in range(1, len(text)):
        redactor = StreamingRedactor()
        output = redactor.push(text[:offset])
        output += redactor.push(text[offset:])
        output += redactor.finish()
        assert output == expected, f"split at {offset}: {output!r}"


def test_streaming_assignment_redaction_handles_single_character_chunks() -> None:
    text = "prefix CLAUDE_CODE_OAUTH_TOKEN=oauth-fixture-value suffix"
    redactor = StreamingRedactor()
    output = "".join(redactor.push(character) for character in text)
    output += redactor.finish()
    assert output == "prefix CLAUDE_CODE_OAUTH_TOKEN=[redacted] suffix"


@pytest.mark.parametrize(
    "text",
    [
        'token="two words, one value" and more',
        "password='it is; long' then secret=\"another one\" end",
        "token=secret=nested,value rest",
        "Authorization: Bearer abc.def and token=xyz; done",
    ],
)
def test_streaming_hides_what_the_whole_text_hides_at_every_split(text: str) -> None:
    """A quoted value ends at its quote, and a joined one with the outer value."""
    for split in range(len(text) + 1):
        redactor = StreamingRedactor()
        shown = redactor.push(text[:split]) + redactor.push(text[split:], final=True)
        assert shown == redact_text(text), split
        assert redactor.pending_text == ""

    redactor = StreamingRedactor()
    shown = "".join(redactor.push(character) for character in text)
    assert shown + redactor.finish() == redact_text(text)


def test_streaming_redactor_is_fresh_per_content_block() -> None:
    first = StreamingRedactor(["sk-ant-reset-fixture-value"])
    first_output = first.push("safe prefix") + first.finish()
    second = StreamingRedactor(["sk-ant-reset-fixture-value"])
    second_output = second.push("safe suffix") + second.finish()
    assert first_output == "safe prefix"
    assert second_output == "safe suffix"


def test_numeric_usage_metadata_is_not_redacted_as_a_token_secret() -> None:
    from apps.harness.redaction import redact_value

    event = {
        "type": "step_finish",
        "tokens": {"prompt_tokens": 8, "completion_tokens": 3, "total_tokens": 11},
        "cost": 0.01,
    }
    assert redact_value(event, ("private-fixture-token",)) == event
    assert redact_value({"tokens": "private-fixture-token"}) == {"tokens": "[redacted]"}
    assert redact_value({"tokens": {"access_token": "private-fixture-token"}}) == {
        "tokens": "[redacted]"
    }


def test_secret_variants_cover_encodings_a_tool_result_may_show() -> None:
    import base64
    import html
    import json
    from urllib.parse import quote, quote_plus

    from apps.harness.redaction import secret_variants, strip_secrets

    secret = 'p@ss "word"/+&<x>'
    variants = secret_variants([secret, ""])
    shown = [
        secret,
        quote(secret, safe=""),
        quote_plus(secret),
        json.dumps({"pw": secret}),
        f'<input value="{html.escape(secret)}">',
    ]
    for text in shown:
        assert "[redacted]" in strip_secrets(text, variants), text
    for prefix in (b"", b"u", b"us", b"user:"):
        for encode in (base64.b64encode, base64.urlsafe_b64encode):
            blob = encode(prefix + secret.encode() + b"!tail").decode()
            assert "[redacted]" in strip_secrets(blob, variants), (prefix, blob)


def test_strip_secrets_changes_nothing_else() -> None:
    from apps.harness.redaction import strip_secrets, strip_secrets_deep

    text = "API_KEY=keep-me token: also-kept hunter2"
    assert strip_secrets(text, ["hunter2"]) == (
        "API_KEY=keep-me token: also-kept [redacted]"
    )
    assert strip_secrets_deep(
        {"a": ["hunter2", 3, ("x hunter2",)], "password": "kept"}, ("hunter2",)
    ) == {"a": ["[redacted]", 3, ("x [redacted]",)], "password": "kept"}


@pytest.mark.parametrize(
    "text",
    [
        "token-" * 3000,
        "a_token_" * 3000 + " x",
        "http://" + ":" * 40_000,
        "token=" * 20_000,
        "authorization: bearer a " * 10_000,
    ],
    ids=["names", "name without value", "url", "assignments", "headers"],
)
def test_redaction_takes_time_proportional_to_the_text(text: str) -> None:
    """Text an agent reads or writes can never keep the shared worker busy."""
    started = time.process_time()

    redact_text(text)
    redactor = StreamingRedactor(["known-secret"])
    redactor.push(text)

    assert time.process_time() - started < 2


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("proxy-authorization: Basic", "proxy-authorization: [redacted]"),
        ("9-token = x, y", "9-token = [redacted], y"),
        ("9token=x", "9token=x"),
        ("tokens: 5", "tokens: 5"),
        ("my_tokens='a b' c", "my_tokens=[redacted] c"),
        ("http://a:b:c@host", "http://[redacted]@host"),
        ("http://host:80/a@b", "http://host:80/a@b"),
        ("CLAUDEAUTHPLACEHOLDER7END", "CLAUDEAUTHPLACEHOLDER7END"),
        (
            "CLAUDEAUTHPLACEHOLDER7END Authorization: Bearer abc",
            "CLAUDEAUTHPLACEHOLDER7END Authorization: Bearer [redacted]",
        ),
    ],
)
def test_names_urls_and_headers_are_recognized_exactly(raw: str, expected: str) -> None:
    assert redact_text(raw) == expected
