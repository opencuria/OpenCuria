"""The image of the workspace: small, and with what the runs of this test need."""

from __future__ import annotations

import json
import shlex

from live_update.api import Json

#: Where the commands of the agents write down when they began and ended.
EFFECTS = "/workspace/effects"

#: ``effect NAME [FILE]``: a command that must happen exactly once, whatever happens to
#: those who wait for it. It lasts until FILE exists.
_EFFECT = f"""\
#!/bin/sh
echo "begin $1 $$" >>{EFFECTS}
tick=0
while [ -n "$2" ] && [ ! -e "$2" ]; do
  tick=$((tick + 1))
  echo "tick $tick"
  sleep 0.5
done
echo "end $1 $$" >>{EFFECTS}
echo "did $1"
"""

#: What the cloud image has and nobody here needs.
_NEEDLESS = (
    "snapd",
    "ubuntu-pro-client",
    "unattended-upgrades",
    "landscape-common",
    "packagekit",
    "bpftrace",
    "bpfcc-tools",
)

#: What the first run would install otherwise, for the desktop that nobody uses here.
_PACKAGES = (
    *("python3-xlib", "python3-pil", "python3-structlog", "python3-gi"),
    *("gir1.2-atspi-2.0", "at-spi2-core", "libatk-adaptor", "libgail-common"),
    *("libglib2.0-bin", "xclip"),
)


def recipe(model: str) -> str:
    """Return the script that prepares the image, for a model at the address *model*.

    It is the last thing the builder runs: the desktop, 3 GB that no run of this test
    looks at, would follow.
    """
    settings = json.dumps({"env": {"ANTHROPIC_BASE_URL": model}})
    return f"""\
cat >/usr/local/bin/effect <<'EFFECT'
{_EFFECT}EFFECT
chmod 755 /usr/local/bin/effect
install -d -m 755 /etc/claude-code
echo {shlex.quote(settings)} >/etc/claude-code/managed-settings.json
chmod 644 /etc/claude-code/managed-settings.json
apt-get purge -y {" ".join(_NEEDLESS)} || true
apt-get autoremove -y || true
apt-get clean
rm -rf /var/lib/apt/lists/* /usr/share/doc /usr/share/man /var/lib/snapd
fstrim -a || true
exit 0
"""


def definition(model: str) -> Json:
    """Return the image definition as the API wants it."""
    return {
        "name": "live update",
        "base_distro": "ubuntu:24.04",
        "packages": list(_PACKAGES),
        "env_vars": {},
        "custom_init_script": recipe(model),
    }


def effects(text: str) -> dict[str, list[str]]:
    """Read which commands began and ended: ``begin`` and ``end`` by name, in order."""
    found: dict[str, list[str]] = {}
    for line in text.splitlines():
        what, name, _process = line.split()
        found.setdefault(name, []).append(what)
    return found
