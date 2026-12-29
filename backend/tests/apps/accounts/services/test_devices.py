"""Device labels of signed-in sessions."""

from __future__ import annotations

import pytest

from apps.accounts.services.devices import UNKNOWN_DEVICE, describe_device


@pytest.mark.parametrize(
    ("user_agent", "label"),
    [
        (
            "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0",
            "Firefox on Linux",
        ),
        (
            (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36 Edg/141.0.0.0"
            ),
            "Edge on Windows",
        ),
        (
            (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
                "(KHTML, like Gecko) Version/18.0 Safari/605.1.15"
            ),
            "Safari on macOS",
        ),
        (
            (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36 OPR/120.0.0.0"
            ),
            "Opera on macOS",
        ),
        (
            (
                "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) "
                "AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/141.0 Mobile/15E148 "
                "Safari/604.1"
            ),
            "Chrome on iOS",
        ),
        (
            (
                "Mozilla/5.0 (iPad; CPU OS 18_0 like Mac OS X) AppleWebKit/605.1.15 "
                "(KHTML, like Gecko) FxiOS/141.0 Mobile/15E148 Safari/605.1.15"
            ),
            "Firefox on iPadOS",
        ),
        (
            (
                "Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/141.0.0.0 Mobile Safari/537.36"
            ),
            "Chrome on Android",
        ),
        (
            (
                "Mozilla/5.0 (X11; CrOS x86_64 16181.0.0) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36"
            ),
            "Chrome on ChromeOS",
        ),
        ("OpenCuria/42 CFNetwork/1568.100.1 Darwin/24.0.0", "OpenCuria app on iOS"),
        ("okhttp/4.12.0", "OpenCuria app on Android"),
        ("Mozilla/5.0 (X11; Linux x86_64)", "Linux"),
        ("SomeBrowser Chrome/1", "Chrome"),
        ("curl/8.5.0", UNKNOWN_DEVICE),
        ("", UNKNOWN_DEVICE),
    ],
)
def test_devices_are_named_by_browser_or_app_and_system(
    user_agent: str, label: str
) -> None:
    assert describe_device(user_agent) == label
