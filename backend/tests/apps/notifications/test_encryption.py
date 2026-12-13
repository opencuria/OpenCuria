"""RFC 8291 message encryption, padding and device key validation."""

import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from apps.notifications.encryption import (
    ACTIVITY_PADDED_SIZE,
    ALERT_PADDED_SIZE,
    RECORD_OVERHEAD,
    RECORD_SIZE,
    Ephemeral,
    Recipient,
    b64url_decode,
    b64url_encode,
    decode_auth_secret,
    decode_receiver_key,
    encrypt,
    encrypt_with,
)

from .conftest import unb64url

INVALID = r"^Invalid base64url value$"
NOT_A_POINT = r"^The encryption key must be an uncompressed P-256 point$"
DOES_NOT_FIT = r"^The message does not fit the padded record$"

#: aes128gcm header (RFC 8188 section 2.1): salt, rs, idlen and the sender key.
HEADER_SIZE = 16 + 4 + 1 + 65


def ciphertext_size(padded_size: int) -> int:
    """Bytes of every message padded to *padded_size*, before base64url."""
    return HEADER_SIZE + padded_size + RECORD_OVERHEAD


def private_key(value: str) -> ec.EllipticCurvePrivateKey:
    return ec.derive_private_key(int.from_bytes(unb64url(value), "big"), ec.SECP256R1())


def test_encryption_matches_the_rfc_8291_example():
    """RFC 8291 section 5 and appendix A, byte for byte."""
    body = encrypt_with(
        b"When I grow up, I want to be a watermelon",
        Recipient(
            receiver_key=unb64url(
                "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7"
                "Vd8pZGH6SRpkNtoIAiw4"
            ),
            auth_secret=unb64url("BTBZMqHH6r4Tts7J_aSIgg"),
        ),
        Ephemeral(
            sender_key=private_key("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"),
            salt=unb64url("DGv6ra1nlYgDCS1FRnbzlw"),
        ),
        padded_size=41,
    )
    assert b64url_encode(body) == (
        "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIg"
        "Dll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVB"
        "St2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"
    )
    assert len(body) == ciphertext_size(41)


@pytest.mark.parametrize("padded_size", [ALERT_PADDED_SIZE, ACTIVITY_PADDED_SIZE])
def test_ciphertext_length_hides_the_message_length(device_keys, padded_size):
    def seal(plaintext: bytes) -> str:
        return encrypt(
            plaintext,
            receiver_key=device_keys.public,
            auth_secret=device_keys.auth_secret,
            padded_size=padded_size,
        )

    short, longest = seal(b"{}"), seal(b"x" * padded_size)
    expected = len(b64url_encode(b"\0" * ciphertext_size(padded_size)))
    assert len(short) == len(longest) == expected
    assert device_keys.decrypt(short) == b"{}"
    assert device_keys.decrypt(longest) == b"x" * padded_size
    with pytest.raises(ValueError, match=DOES_NOT_FIT):
        seal(b"x" * (padded_size + 1))


def test_every_message_is_one_record(device_keys):
    assert ciphertext_size(ACTIVITY_PADDED_SIZE) - HEADER_SIZE <= RECORD_SIZE
    largest = RECORD_SIZE - RECORD_OVERHEAD
    recipient = Recipient(
        decode_receiver_key(device_keys.public),
        decode_auth_secret(device_keys.auth_secret),
    )
    ephemeral = Ephemeral(ec.generate_private_key(ec.SECP256R1()), salt=b"0" * 16)

    body = encrypt_with(b"", recipient, ephemeral, padded_size=largest)
    assert len(body) == ciphertext_size(largest)
    assert body[16:20] == RECORD_SIZE.to_bytes(4, "big")
    with pytest.raises(ValueError, match=DOES_NOT_FIT):
        encrypt_with(b"", recipient, ephemeral, padded_size=largest + 1)


@pytest.mark.parametrize(("auth_secret", "salt"), [(16, 15), (15, 16), (17, 17)])
def test_auth_secret_and_salt_are_16_bytes(device_keys, auth_secret, salt):
    recipient = Recipient(decode_receiver_key(device_keys.public), b"0" * auth_secret)

    with pytest.raises(ValueError, match=r"^auth_secret and salt are 16 bytes$"):
        encrypt_with(
            b"{}",
            recipient,
            Ephemeral(ec.generate_private_key(ec.SECP256R1()), salt=b"0" * salt),
            padded_size=ALERT_PADDED_SIZE,
        )


@pytest.mark.parametrize("size", range(1, 18))
def test_base64url_round_trips_every_length_without_padding(size):
    data = bytes(range(250, 250 - size, -1))

    encoded = b64url_encode(data)

    assert "=" not in encoded
    assert b64url_decode(encoded) == data


def test_base64url_drops_only_the_padding():
    assert b64url_encode(b"\x00\x00\x17") == "AAAX"


@pytest.mark.parametrize(
    ("value", "error"),
    [
        ("", INVALID),
        ("AAAAA", INVALID),
        ("BAAA", NOT_A_POINT),
        # 65 bytes without the uncompressed-point prefix
        ("A" * 87, NOT_A_POINT),
        # prefix 0x04 but not a point on the curve
        ("B" + "A" * 86, "Invalid EC key"),
        (
            "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZ+",
            INVALID,
        ),
        (
            (
                "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7"
                "Vd8pZGH6SRpkNtoIAiw4="
            ),
            INVALID,
        ),
    ],
)
def test_receiver_keys_must_be_uncompressed_p256_points(value, error):
    with pytest.raises(ValueError, match=error):
        decode_receiver_key(value)


def test_valid_receiver_key_and_auth_secret(device_keys):
    assert len(decode_receiver_key(device_keys.public)) == 65
    assert decode_auth_secret(device_keys.auth_secret) == device_keys.auth


@pytest.mark.parametrize(
    ("value", "error"),
    [
        ("", INVALID),
        ("c2hvcnQ", r"^The auth secret must be 16 bytes$"),
        ("A" * 23, r"^The auth secret must be 16 bytes$"),
        ("A" * 21 + "!", INVALID),
    ],
)
def test_auth_secrets_are_16_bytes(value, error):
    with pytest.raises(ValueError, match=error):
        decode_auth_secret(value)
