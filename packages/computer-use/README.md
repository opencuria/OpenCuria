# @opencuria/computer-use

Chat-scoped Computer Use MCP runtime for workspace Linux desktops. The backend
keeps one runtime per chat (idle timeout `COMPUTER_USE_SESSION_IDLE_SECONDS`) and
controls plugin exposure and lifecycle; this package has no provider credentials
or model loop.

- `src/api.ts` is the agent-facing API, documented in `src/contract.json`.
- `native/linux.py` reads AT-SPI directly over D-Bus and keeps an event-maintained
  mirror of each bound window's tree. Element IDs follow AT-SPI object identity.
  No browser debugging port is required. Applications without an accessibility
  interface still need screenshots and window-relative input.

## Test and build

Unit tests need no desktop (`test/fixtures/native_ax.py` is an in-memory AT-SPI
bus):

```sh
npm test -w @opencuria/computer-use
```

Real Chrome, GTK, Qt and Thunar checks on a running workspace desktop (Qt needs
`python3-pyqt5`, GTK `gir1.2-gtk-3.0`; `CUA_REFERENCE_ROOT=/nonexistent` skips the
optional proprietary reference comparison):

```sh
npm run build -w @opencuria/computer-use
OPENCURIA_CUA_DESKTOP_TEST=1 CUA_REFERENCE_ROOT=/nonexistent node --test --test-concurrency=1 packages/computer-use/test/*.test.mjs
```

To check installed package bytes, set `CUA_TEST_NODE` and `CUA_TEST_SERVER` to the
installed Node and `server.js` paths for `accessibility.test.mjs`. After source
changes run `node build.mjs` and `python3 pack.py`, which writes the runner asset
`runner/src/runtime/assets/computer-use-<version>.*`.
