import { fileURLToPath } from "node:url";
import platform from "./src/platform/test-vite.config";
import { sharedTest } from "../vitest.shared";

export default {
  ...platform,
  root: fileURLToPath(new URL(".", import.meta.url)),
  test: {
    // Jest tests the React Native UI of the same sources (jest.config.cjs),
    // so each runner measures the files its tests load.
    ...sharedTest({
      measured: ["src/**", "plugins/**", "scripts/**", "app.config.ts"],
      allMeasured: false,
      reports: "coverage/logic",
    }),
    environment: "node",
    include: [
      "*.test.ts",
      "src/**/*.test.ts",
      "plugins/**/*.test.ts",
      "scripts/**/*.test.ts",
      "test/project/**/*.test.ts",
    ],
  },
};
