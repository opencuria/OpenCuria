"""The account behind an authenticated REST request."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory
from ninja.errors import AuthenticationError

from apps.accounts.api_auth import authenticated_user
from apps.accounts.tests.factories import create_user

pytestmark = pytest.mark.django_db


def test_authenticated_user_returns_the_account_of_the_request(
    rf: RequestFactory,
) -> None:
    request = rf.get("/")
    request.user = create_user("member@example.com")

    assert authenticated_user(request) == request.user


def test_authenticated_user_answers_401_without_an_account(rf: RequestFactory) -> None:
    request = rf.get("/")
    request.user = AnonymousUser()

    with pytest.raises(AuthenticationError) as error:
        authenticated_user(request)

    assert error.value.status_code == 401
