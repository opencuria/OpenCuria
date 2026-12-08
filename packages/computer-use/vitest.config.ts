import { packageConfig } from "../../vitest.shared";

export default packageConfig(import.meta.url, {
  include: ["test/*.test.mjs"],
  // The tests start real processes (the built MCP server and worker, the
  // fake Linux driver): one process per test file, each test up to 30 s.
  pool: "forks",
  testTimeout: 30_000,
});
