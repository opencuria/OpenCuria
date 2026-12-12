import { packageConfig } from "../../vitest.shared";

/** Why a process entry is no coverage subject; eslint.config.ts bans its branches. */
const CHILD_PROCESS =
  "Process wiring only: the tests run it in child processes (the built worker, the bundled runtime), out of reach of this process's V8 coverage.";

/** Why a test may skip itself: CI has no desktop and no reference runtime. */
const DESKTOP =
  "Drives real apps on a workspace desktop (OPENCURIA_CUA_DESKTOP_TEST: Xvfb, GTK, Thunar); CI runs none, the README's desktop command does.";
const CHROME = `${DESKTOP} Also needs Google Chrome.`;
const QT = `${DESKTOP} Also needs python3-pyqt5.`;
const REFERENCE =
  "Compares with the proprietary ChatGPT reference runtime (CUA_REFERENCE_ROOT), which only a ChatGPT desktop install has.";

export default packageConfig(import.meta.url, {
  include: ["test/*.test.mjs"],
  // The tests start real processes (the built MCP server and worker, the
  // fake Linux driver): one process per test file, each test up to 30 s.
  pool: "forks",
  testTimeout: 30_000,
  runtimeSkips: {
    "test/api.compatibility.test.mjs > same native app inputs produce the reference observations, return values and validation errors":
      REFERENCE,
    "test/server.compatibility.test.mjs > original ChatGPT contract: schemas, text channels, images, errors, lexical state and reset":
      REFERENCE,
    "test/server.browser.test.mjs > real Chrome: navigate with native keys and paste, without activation or browser automation":
      CHROME,
    "test/server.desktop.test.mjs > real GTK desktop: AX, Unicode typing, clipboard, screenshots, and stale bindings":
      DESKTOP,
    "test/server.accessibility.test.mjs > real Chrome: a manually opened window exposes working web AX controls without CDP or force flags":
      CHROME,
    "test/server.accessibility.test.mjs > real Chrome: an agent-launched window exposes working web AX controls without CDP or force flags":
      CHROME,
    "test/server.accessibility.test.mjs > real Qt: pre-existing native window exposes actionable AX controls":
      QT,
    "test/server.accessibility.test.mjs > real Thunar: attach to an existing file manager and open a folder by AX index":
      DESKTOP,
    "test/server.interaction.test.mjs > real Chrome: queries, waits, setValue, contexts, modals and an event-maintained tree":
      CHROME,
    "test/server.interaction.test.mjs > real Chrome: native file dialogs and file drops":
      CHROME,
    "test/server.interaction.test.mjs > real Chrome: a gallery of common web widgets and patterns":
      CHROME,
    "test/server.interaction.test.mjs > real GTK: a whole form by queries, layout contexts and its file dialog":
      DESKTOP,
    "test/server.interaction.test.mjs > real Qt: a whole form by queries, layout contexts and its file dialog":
      QT,
  },
  unmeasured: {
    "src/worker.ts": `${CHILD_PROCESS} Its decisions live in kernel.ts.`,
    "src/supervisor.ts": `${CHILD_PROCESS} Its decisions live in supervision.ts.`,
  },
});
