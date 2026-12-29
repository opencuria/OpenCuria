"""Short device labels for the list of signed-in sessions.

Only the browser or app and the operating system are named, from the
``User-Agent`` the session signed in with; the label never decides access.
"""

from __future__ import annotations

#: Browsers by a marker of their user agent; earlier entries win (Edge and
#: Opera also announce Chrome, Chrome also announces Safari).
_BROWSERS = (
    ("Edg/", "Edge"),
    ("OPR/", "Opera"),
    ("Firefox/", "Firefox"),
    ("FxiOS/", "Firefox"),
    ("CriOS/", "Chrome"),
    ("Chrome/", "Chrome"),
    ("Safari/", "Safari"),
)
_SYSTEMS = (
    ("iPhone", "iOS"),
    ("iPad", "iPadOS"),
    ("Android", "Android"),
    ("Windows", "Windows"),
    ("Mac OS X", "macOS"),
    ("Macintosh", "macOS"),
    ("CrOS", "ChromeOS"),
    ("Linux", "Linux"),
)
#: HTTP stacks of the mobile app, which sends no browser user agent.
_MOBILE_APP = (
    ("okhttp", "Android"),
    ("CFNetwork", "iOS"),
    ("Darwin", "iOS"),
)

UNKNOWN_DEVICE = "Unknown device"


def _first(user_agent: str, markers: tuple[tuple[str, str], ...]) -> str | None:
    return next((label for marker, label in markers if marker in user_agent), None)


def describe_device(user_agent: str) -> str:
    """Return e.g. "Firefox on Linux" or "OpenCuria app on iOS"."""
    if not user_agent.startswith("Mozilla/"):
        system = _first(user_agent, _MOBILE_APP)
        if system is not None:
            return f"OpenCuria app on {system}"
    browser = _first(user_agent, _BROWSERS)
    system = _first(user_agent, _SYSTEMS)
    if browser and system:
        return f"{browser} on {system}"
    return browser or system or UNKNOWN_DEVICE
