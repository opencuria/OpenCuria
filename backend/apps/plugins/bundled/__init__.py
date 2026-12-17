"""Integrations shipped with OpenCuria: identities, catalog lock and icons.

``catalog.lock.json`` and ``icons/`` are written by ``manage.py
sync_mcp_catalog`` from the MCP Registry; review their diff like code.
"""

from pathlib import Path

#: Directory of the catalog lock file and the bundled icons.
DATA_DIR = Path(__file__).resolve().parent
LOCK_FILE = DATA_DIR / "catalog.lock.json"
ICONS_DIR = DATA_DIR / "icons"
