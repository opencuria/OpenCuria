import { packageConfig } from "../../vitest.shared";

/** Why a process entry is no coverage subject; eslint.config.ts bans its branches. */
const CHILD_PROCESS =
  "Process wiring only: the tests run it in child processes (the built worker, the bundled runtime), out of reach of this process's V8 coverage.";

export default packageConfig(import.meta.url, {
  include: ["test/*.test.mjs"],
  // The tests start real processes (the built MCP server and worker, the
  // fake Linux driver): one process per test file, each test up to 30 s.
  pool: "forks",
  testTimeout: 30_000,
  unmeasured: {
    "src/worker.ts": `${CHILD_PROCESS} Its decisions live in kernel.ts.`,
    "src/supervisor.ts": `${CHILD_PROCESS} Its decisions live in supervision.ts.`,
  },
});
