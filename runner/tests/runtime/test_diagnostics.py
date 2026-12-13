"""Lifecycle failure codes: classified for the backend, messages stay here."""

from __future__ import annotations

import asyncio
import errno

import pytest

from src.runtime.diagnostics import (
    BUILD_SCRIPT_FAILED,
    CODES,
    HANDLER_FAILED,
    INSUFFICIENT_STORAGE,
    WORKSPACE_UNREACHABLE,
    OperationError,
    OperationRejectedError,
    failure_code,
)


def test_failure_code_classifies_without_messages():
    assert failure_code(OperationError("build_script_failed", "exit 1")) == (
        "build_script_failed"
    )
    wrapped = RuntimeError("Image conversion failed")
    wrapped.__cause__ = OSError(errno.ENOSPC, "No space left on device")
    assert failure_code(wrapped) == "insufficient_storage"
    assert failure_code(asyncio.TimeoutError()) == "handler_failed"
    with pytest.raises(ValueError, match="Unknown diagnostic code"):
        OperationRejectedError("not_a_code", "refused")


def test_operation_errors_keep_their_code_and_message():
    error = OperationRejectedError(BUILD_SCRIPT_FAILED, "exit 3 in /secret/path")

    assert isinstance(error, OperationError)
    assert (error.code, str(error)) == (BUILD_SCRIPT_FAILED, "exit 3 in /secret/path")
    assert failure_code(error) == BUILD_SCRIPT_FAILED


def test_the_interactive_unreachable_code_is_no_lifecycle_code():
    assert WORKSPACE_UNREACHABLE not in CODES
    with pytest.raises(ValueError, match="Unknown diagnostic code"):
        OperationError(WORKSPACE_UNREACHABLE, "ssh dropped")


def test_a_coded_error_anywhere_in_the_chain_wins():
    outer = RuntimeError("cleanup failed")
    middle = RuntimeError("retry failed")
    outer.__cause__ = middle
    middle.__context__ = OperationError(BUILD_SCRIPT_FAILED, "exit 1")

    assert failure_code(outer) == BUILD_SCRIPT_FAILED


def test_implicit_context_is_followed_when_there_is_no_cause():
    outer = RuntimeError("copy failed")
    outer.__context__ = OSError(errno.ENOSPC, "No space left on device")

    assert failure_code(outer) == INSUFFICIENT_STORAGE


def test_the_explicit_cause_is_followed_before_the_context():
    outer = RuntimeError("copy failed")
    outer.__cause__ = OperationError(BUILD_SCRIPT_FAILED, "exit 1")
    outer.__context__ = OSError(errno.ENOSPC, "No space left on device")

    assert failure_code(outer) == BUILD_SCRIPT_FAILED


def test_messages_are_matched_case_insensitively_also_as_text():
    assert failure_code("qemu-img: NO SPACE LEFT on device") == INSUFFICIENT_STORAGE
    assert failure_code("permission denied") == HANDLER_FAILED


def test_cyclic_chains_end_without_a_code():
    first = RuntimeError("first")
    second = RuntimeError("second")
    first.__cause__ = second
    second.__cause__ = first

    assert failure_code(first) == HANDLER_FAILED
