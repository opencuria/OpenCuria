import { fileURLToPath } from "node:url";
import { defineConfig } from "vitest/config";
import { sharedTest } from "../../vitest.shared";

export default defineConfig({
  root: fileURLToPath(new URL(".", import.meta.url)),
  test: {
    ...sharedTest({ measured: ["src/**"] }),
    environment: "node",
    include: ["test/*.test.mjs"],
    // The tests start real processes (the built MCP server and worker, the
    // fake Linux driver): one process per test file, each test up to 30 s.
    pool: "forks",
    testTimeout: 30_000,
  },
});
