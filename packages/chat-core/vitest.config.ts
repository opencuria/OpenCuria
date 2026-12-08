import { fileURLToPath } from "node:url";
import { sharedTest } from "../../vitest.shared";

export default {
  root: fileURLToPath(new URL(".", import.meta.url)),
  test: {
    ...sharedTest({ measured: ["src/**"] }),
    environment: "node",
    include: ["test/**/*.{test,spec}.ts"],
  },
};
