import { defineConfig } from "vitest/config";
import { fileURLToPath } from "node:url";
import { sharedTest } from "../../vitest.shared";

export default defineConfig({
  root: fileURLToPath(new URL(".", import.meta.url)),
  test: {
    ...sharedTest({ measured: ["src/**"] }),
    environment: "node",
    include: ["test/**/*.{test,spec}.ts"],
  },
});
