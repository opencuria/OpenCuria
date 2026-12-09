"""The server identity derived from DJANGO_SECRET_KEY and its VAPID tokens."""

import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from apps.notifications.configuration import get_push_settings
from apps.notifications.vapid import TOKEN_LIFETIME, derive_identity

from .conftest import PROXY_URL, unb64url

pytestmark = pytest.mark.usefixtures("push_settings")


def test_identity_is_stable_for_a_secret_key():
    """Changing the derivation would make every device register again."""
    identity = derive_identity("opencuria-vapid-test-secret")

    assert identity.public_key == (
        "BPcP9jqeeuYB0AXopZ1uKVmChtJAxos9XMAJYvj4xqxQTP4HMfNEKjvmzubMUbD4A0XSfjSZ"
        "YAE8fM3ha55PrZY"
    )
    token = identity.authorization(PROXY_URL)[0].split("t=", 1)[1].split(",")[0]
    public_key = ec.EllipticCurvePublicKey.from_encoded_point(
        ec.SECP256R1(), unb64url(identity.public_key)
    )
    assert jwt.decode(token, public_key, algorithms=["ES256"], audience=PROXY_URL)


def test_tokens_expire_relative_to_the_given_time_or_now():
    identity = get_push_settings().identity

    assert identity.authorization(PROXY_URL, 1_000_000)[1] == 1_000_000 + TOKEN_LIFETIME
    before = int(time.time())
    expires = identity.authorization(PROXY_URL)[1]
    assert before + TOKEN_LIFETIME <= expires <= int(time.time()) + TOKEN_LIFETIME


def test_identity_follows_the_secret_key(settings):
    first = get_push_settings().identity.public_key
    assert get_push_settings().identity.public_key == first
    raw = unb64url(first)
    assert len(raw) == 65
    assert raw[0] == 0x04
    settings.SECRET_KEY = "another-secret-key"
    assert get_push_settings().identity.public_key != first


def test_tokens_name_the_proxy_and_expire_within_a_day():
    identity = get_push_settings().identity
    now = int(time.time())
    header, expires = identity.authorization(PROXY_URL, now)
    scheme, params = header.split(" ", 1)
    values = dict(part.strip().split("=", 1) for part in params.split(","))
    assert scheme == "vapid"
    assert values["k"] == identity.public_key
    claims = jwt.decode(
        values["t"],
        identity.private_key.public_key(),
        algorithms=["ES256"],
        audience=PROXY_URL,
    )
    assert jwt.get_unverified_header(values["t"])["alg"] == "ES256"
    assert claims["exp"] == expires == now + TOKEN_LIFETIME
    assert TOKEN_LIFETIME <= 24 * 60 * 60
    # No contact claim: the proxy gets no operator contact.
    assert set(claims) == {"aud", "exp"}
