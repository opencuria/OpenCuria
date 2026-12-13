import { defineConfig } from "eslint/config";
import { packageConfigs, restrictedSyntax } from "../../eslint.shared";

/**
 * The process entries coverage leaves out (vitest.config.ts `unmeasured`)
 * stay process wiring: any branch belongs in a module the tests run in
 * process.
 */
const WIRING_ONLY =
  "Process wiring only (no coverage, see vitest.config.ts): move the decision into a module the tests run in process.";

export default defineConfig(packageConfigs(import.meta.dirname, "node"), {
  name: "computer-use/process-wiring",
  files: ["src/worker.ts", "src/supervisor.ts"],
  rules: restrictedSyntax({
    extra: [
      {
        selector:
          ":matches(IfStatement, ConditionalExpression, LogicalExpression, SwitchStatement, " +
          "ForStatement, ForInStatement, ForOfStatement, WhileStatement, DoWhileStatement, " +
          "TryStatement, ChainExpression, AssignmentPattern)",
        message: WIRING_ONLY,
      },
      {
        selector: String.raw`AssignmentExpression[operator=/^(\|\||&&|\?\?)=$/]`,
        message: WIRING_ONLY,
      },
    ],
  }),
});
