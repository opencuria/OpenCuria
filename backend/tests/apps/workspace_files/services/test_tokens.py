"""Signed link tokens: read, upload and Git blob scopes, expiry and forgery."""

from __future__ import annotations

import pytest

from apps.workspace_files.services import tokens

pytestmark = pytest.mark.django_db(transaction=True)


def test_read_tokens_are_deterministic_scoped_and_expire():
    expiry = tokens.read_link_expiry(now=1000)
    assert expiry == 3600 + 3600
    token = tokens.issue_read_token(
        tokens.LinkScope(7, "org", "ws"),
        path="/workspace/a",
        expires_at=expiry,
    )
    again = tokens.issue_read_token(
        tokens.LinkScope(7, "org", "ws"),
        path="/workspace/a",
        expires_at=expiry,
    )
    assert token == again
    claims = tokens.verify_token(token, "read", now=1000)
    assert claims is not None
    assert claims.path == "/workspace/a"
    assert claims.user_id == 7
    assert tokens.verify_token(token, "upload", now=1000) is None
    assert tokens.verify_token(token, "read", now=expiry) is None
    assert tokens.verify_token(token[:-2] + "xx", "read", now=1000) is None
    assert tokens.verify_token("garbage", "read") is None


def test_upload_tokens_carry_the_exact_file():
    token, expires_at = tokens.issue_upload_token(
        tokens.LinkScope(1, "org", "ws"),
        tokens.UploadTarget("/workspace/in", "a.txt", 3, "replace"),
        now=100,
    )
    assert expires_at == 100 + tokens.UPLOAD_LINK_LIFETIME_SECONDS
    claims = tokens.verify_token(token, "upload", now=100)
    assert claims is not None
    assert (claims.filename, claims.size, claims.conflict) == ("a.txt", 3, "replace")
    assert tokens.verify_token(token, "read", now=100) is None


def test_blob_tokens_name_one_git_object_and_only_stream_it():
    object_id = "a" * 40
    token = tokens.issue_blob_token(
        tokens.LinkScope(3, "org", "ws"),
        path="/workspace/repo/logo.png",
        repo="/workspace/repo",
        object_id=object_id,
        expires_at=5000,
    )
    claims = tokens.verify_token(token, "blob", now=1000)
    assert claims is not None
    assert claims.operation == "blob"
    assert (claims.repo, claims.object_id) == ("/workspace/repo", object_id)
    assert tokens.verify_token(token, "read", now=1000) is None
    assert tokens.verify_token(token, "upload", now=1000) is None
    read = tokens.issue_read_token(
        tokens.LinkScope(3, "org", "ws"), path="/a", expires_at=5000
    )
    assert tokens.verify_token(read, "blob", now=1000) is None
    forged = tokens.issue_blob_token(
        tokens.LinkScope(3, "org", "ws"),
        path="/workspace/repo/logo.png",
        repo="/workspace/repo",
        object_id="HEAD",
        expires_at=5000,
    )
    assert tokens.verify_token(forged, "blob", now=1000) is None
