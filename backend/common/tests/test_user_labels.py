"""Owner labels never reveal an email address or authentication identifier."""

from dataclasses import dataclass

import pytest

from common.user_labels import owner_label


@dataclass(frozen=True)
class Owner:
    pk: int
    name: str

    def get_full_name(self) -> str:
        return self.name


@pytest.mark.parametrize(
    ("name", "expected"),
    [(" Ada Lovelace ", "Ada Lovelace"), ("", "User 42"), ("a@b.test", "User 42")],
)
def test_owner_labels_preserve_privacy(name: str, expected: str) -> None:
    """Use the existing display name or an opaque owner ID fallback."""
    assert owner_label(Owner(42, name)) == expected
    assert owner_label(None) == "Unknown owner"
