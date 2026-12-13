import type { Linter } from "eslint";
import { defineConfig, globalIgnores } from "eslint/config";
import react from "eslint-plugin-react";
import reactHooks from "eslint-plugin-react-hooks";
import globals from "globals";
import {
  APP_PACKAGES,
  architectureRules,
  baseConfigs,
  formattingOff,
  restrictedSyntax,
  testRules,
  typeScriptConfigs,
} from "../eslint.shared";

const reactRecommended = react.configs.flat["recommended"];
const reactJsxRuntime = react.configs.flat["jsx-runtime"];
if (!reactRecommended || !reactJsxRuntime) {
  throw new Error("eslint-plugin-react no longer ships its flat presets");
}

/**
 * The whole react-hooks `recommended` set (rules of hooks, exhaustive deps and
 * the React Compiler checks such as refs, immutability, purity and
 * set-state-in-effect), every rule as an error.
 */
const reactHooksRecommendedAsErrors: Linter.RulesRecord = Object.fromEntries(
  Object.keys(reactHooks.configs.recommended.rules).map((rule) => [
    rule,
    "error" as const,
  ]),
);

const APP_FILES = ["**/*.{ts,tsx}"];
const NODE_SCRIPTS = [
  "*.cjs",
  "plugins/**/*.js",
  "scripts/**/*.mjs",
  "test/**/*.cjs",
];

export default defineConfig(
  globalIgnores([
    "android/**",
    "ios/**",
    ".expo/**",
    "expo-env.d.ts",
    "modules/*/android/build/**",
    "coverage/**",
    "dist/**",
  ]),

  ...baseConfigs,

  {
    name: "mobile/react",
    files: APP_FILES,
    plugins: { react },
    settings: { react: { version: "detect" } },
    languageOptions: {
      ...reactRecommended.languageOptions,
      globals: globals["react-native"],
    },
    rules: { ...reactRecommended.rules, ...reactJsxRuntime.rules },
  },

  {
    name: "mobile/react-hooks",
    files: APP_FILES,
    // Only meta and rules: the plugin's own `configs` typing does not match ESLint's.
    plugins: {
      "react-hooks": { meta: reactHooks.meta, rules: reactHooks.rules },
    },
    rules: reactHooksRecommendedAsErrors,
  },

  ...typeScriptConfigs({
    // Expo owns tsconfig.json (the app), so tests and tooling are separate
    // projects listed explicitly instead of project references.
    project: [
      "./tsconfig.json",
      "./tsconfig.test.json",
      "./tsconfig.node.json",
    ],
    tsconfigRootDir: import.meta.dirname,
  }),

  {
    name: "mobile/node-scripts",
    files: NODE_SCRIPTS,
    languageOptions: { globals: globals.node },
  },
  {
    name: "mobile/commonjs",
    files: ["*.cjs", "plugins/**/*.js", "test/**/*.cjs"],
    languageOptions: { sourceType: "commonjs" },
  },
  {
    name: "mobile/jest-setup",
    files: ["test/**/*.cjs"],
    languageOptions: { globals: globals.jest },
  },
  {
    // Scripts injected into published apps run as plain scripts in React Native.
    name: "mobile/app-runtime-scripts",
    files: ["modules/**/*.js"],
    languageOptions: {
      sourceType: "script",
      globals: globals["react-native"],
    },
  },

  ...architectureRules([APP_PACKAGES.webapp]),
  {
    // Expo Router routes only render a screen of src/screens (the test
    // layout rule asks them for no test): no function besides the route's
    // component.
    name: "mobile/routes",
    files: ["app/**/*.tsx"],
    rules: restrictedSyntax({
      extra: [
        {
          selector:
            ":function:not(ExportDefaultDeclaration > FunctionDeclaration)",
          message:
            "A route only renders a screen of src/screens: its default-exported component is its one function.",
        },
      ],
    }),
  },
  testRules,
  formattingOff,
);
