"""Tests for the durable command wire format between API and execution."""

from __future__ import annotations

import json
import uuid

import pytest
from pydantic import TypeAdapter, ValidationError

from apps.harness.contracts.commands import (
    QuestionCommand,
    StartCommand,
    failure,
    parse_payload,
    parse_result,
)


def test_failure_has_no_resource_and_defaults_to_a_conflict() -> None:
    assert failure("stopped", "The run stopped") == {
        "ok": False,
        "error": {
            "type": "ConflictError",
            "code": "stopped",
            "message": "The run stopped",
        },
    }
    assert failure("gone", "m", kind="NotFoundError")["error"]["type"] == (
        "NotFoundError"
    )


def test_parse_result_reads_successes_and_failures() -> None:
    assert parse_result('{"ok": true, "value": {"a": [1, null]}}') == {
        "ok": True,
        "value": {"a": [1, None]},
    }
    failed = failure("c", "m")
    assert parse_result(json.dumps(failed)) == failed
    detailed = {
        "ok": False,
        "error": {
            "type": "NotFoundError",
            "code": "not_found",
            "message": "m",
            "resource": "session",
            "identifier": None,
        },
    }
    assert parse_result(json.dumps(detailed)) == detailed


@pytest.mark.parametrize(
    "raw",
    [
        "not json",
        "[]",
        '{"ok": true}',
        '{"ok": false, "value": 1}',
        '{"ok": false, "error": {"type": "X", "code": "c"}}',
        '{"ok": "yes", "value": 1}',
    ],
)
def test_parse_result_refuses_other_documents(raw: str) -> None:
    with pytest.raises(ValidationError):
        parse_result(raw)


def test_parse_payload_accepts_only_objects() -> None:
    assert parse_payload('{"session_id": "x"}') == {"session_id": "x"}
    with pytest.raises(ValueError, match="Input should be an object"):
        parse_payload("[1]")


def test_payloads_refuse_unknown_fields() -> None:
    session_id = str(uuid.uuid4())
    start = TypeAdapter(StartCommand)
    assert start.validate_python({"session_id": session_id, "prompt": "p"}) == {
        "session_id": uuid.UUID(session_id),
        "prompt": "p",
    }
    with pytest.raises(ValidationError, match="extra"):
        start.validate_python({"session_id": session_id, "prompt": "p", "x": 1})
    question = TypeAdapter(QuestionCommand)
    with pytest.raises(ValidationError):
        question.validate_python(
            {"session_id": session_id, "question_id": "nope", "answers": []}
        )
