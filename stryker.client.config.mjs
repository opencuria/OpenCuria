import { strykerConfig } from "./stryker.shared.mjs";

// packages/client's REST client: bearer and organization headers, same-origin
// API paths, the single-flight token refresh and the adoption of rotated
// tokens (setTokens) only while the session they belong to is current.
export default strykerConfig({
  name: "client",
  vitestConfig: "packages/client/vitest.config.ts",
  mutate: ["packages/client/src/api.ts"],
  tests: ["packages/client/test/api{,.*}.test.ts"],
  sandbox: ["packages/tsconfig.base.json", "packages/client"],
  exclude: ["/packages/client/coverage"],
  floor: 59,
});
