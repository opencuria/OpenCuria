# @opencuria/computer-use

Chat-scoped Computer Use MCP runtime for workspace Linux desktops. The backend
keeps one runtime per chat (idle timeout `COMPUTER_USE_SESSION_IDLE_SECONDS`) and
controls plugin exposure and lifecycle; this package has no provider credentials
or model loop.

- `src/api.ts` is the agent-facing API (`app.ts`, `windows.ts`, `tree.ts`),
  documented in `src/contract.json`.
- `native/` is the Linux driver: `linux.py` serves JSON lines, `driver.py`
  dispatches to one module per responsibility (AT-SPI bus, tree mirror,
  presentation, elements, actions, input, observation, files); `desktop.py`
  declares the state and operations those modules share. It reads AT-SPI
  directly over D-Bus and keeps an event-maintained mirror of each bound window's
  tree. Element IDs follow AT-SPI object identity. No browser debugging port is
  required. Applications without an accessibility interface still need
  screenshots and window-relative input. The modules ship flat next to
  `linux.py`; the runner's `computer_use_artifact.FILES` lists every one.

## Test and build

Unit tests need no desktop. The driver tests in `test/native/` (one `test_<module>.py`
per `native/` module) run against the in-memory AT-SPI bus in `driver_fixtures.py`:

```sh
npm test -w @opencuria/computer-use
python3 -m unittest discover -s packages/computer-use/test/native  # driver only
```

The driver runs on the guests' Python 3.8+; Ruff, Pyright (strict, Python 3.8)
and vulture check it like the Python projects (`.venv` from `requirements-dev.txt`,
commands in `AGENTS.md`).

Real Chrome, GTK, Qt and Thunar checks on a running workspace desktop (Qt needs
`python3-pyqt5`, GTK `gir1.2-gtk-3.0`; `CUA_REFERENCE_ROOT=/nonexistent` skips the
optional proprietary reference comparison; `CUA_TEST_CHROME` names the Chrome
binary). One test file at a time: drivers on the same display exclude each other.

```sh
npm run build -w @opencuria/computer-use
cd packages/computer-use
OPENCURIA_CUA_DESKTOP_TEST=1 CUA_REFERENCE_ROOT=/nonexistent npx vitest run --no-file-parallelism
```

To check installed package bytes, set `CUA_TEST_NODE` and `CUA_TEST_SERVER` to the
installed Node and `server.js` paths for `server.accessibility.test.mjs`. Installed
runtimes reject changed bytes, so every source change needs a new version in
`package.json`, `src/protocol.ts`, the runner's `computer_use_artifact.VERSION`
and the backend's `bundled/computer_use.VERSION`. Then run `node build.mjs` and
`python3 pack.py`, which writes the runner asset
`runner/src/runtime/assets/computer-use-<version>.*`, and delete the old one.
