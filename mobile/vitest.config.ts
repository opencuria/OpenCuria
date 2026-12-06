import { fileURLToPath } from "node:url";
import platform from "./src/platform/test-vite.config";

export default {
  ...platform,
  root: fileURLToPath(new URL(".", import.meta.url)),
  test: {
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
