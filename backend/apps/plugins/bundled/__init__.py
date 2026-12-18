"""Integrations shipped with OpenCuria: identities, catalog lock, icons, skills.

``catalog.lock.json``, ``icons/`` and ``skills/`` are written by ``manage.py
sync_mcp_catalog`` from the MCP Registry (or the allowlist, for hosted servers
it does not list) and the allowlisted Git repositories (skill folders at
pinned commits); review their diff like code.
"""

from pathlib import Path

#: Directory of the catalog lock file and the bundled icons.
DATA_DIR = Path(__file__).resolve().parent
LOCK_FILE = DATA_DIR / "catalog.lock.json"
ICONS_DIR = DATA_DIR / "icons"
SKILLS_DIR = DATA_DIR / "skills"
