import { defineConfig, globalIgnores } from "eslint/config";
import globals from "globals";
import {
  APP_PACKAGES,
  architectureRules,
  baseConfigs,
  formattingOff,
  typeScriptConfigs,
} from "./eslint.shared";

// The repository root's own TypeScript (tsconfig.node.json): the shared ESLint,
// knip and Vitest configs and the Vitest setup. Each workspace lints itself.
export default defineConfig(
  globalIgnores(["*/"]),
  ...baseConfigs,
  ...typeScriptConfigs({
    project: "./tsconfig.node.json",
    tsconfigRootDir: import.meta.dirname,
  }),
  { name: "root/node", languageOptions: { globals: globals.node } },
  ...architectureRules([APP_PACKAGES.webapp, APP_PACKAGES.mobile]),
  formattingOff,
);
