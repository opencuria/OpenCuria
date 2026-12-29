"""Where the workspace's shared browser listens, for every app that reaches it.

The runner's ``opencuria-browser`` launcher (Linux guests) starts Chrome
with DevTools on this loopback port; Playwright attaches to it and the
backend fills website logins through it. Keep both in sync.
"""

from __future__ import annotations

#: DevTools port of the shared browser, bound to the guest's loopback only.
CDP_PORT = 39222
#: The launcher the runner installs into Linux guests.
LAUNCHER = "/usr/local/bin/opencuria-browser"
