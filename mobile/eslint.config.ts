import { defineConfig, globalIgnores } from "eslint/config";
import react from "eslint-plugin-react";
import reactHooks from "eslint-plugin-react-hooks";
import globals from "globals";
import {
  APP_PACKAGES,
  architectureRules,
  baseConfigs,
  formattingOff,
  testRelaxations,
  typeScriptConfigs,
} from "../eslint.shared";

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
      ...react.configs.flat.recommended.languageOptions,
      globals: globals["react-native"],
    },
    rules: {
      ...react.configs.flat.recommended.rules,
      ...react.configs.flat["jsx-runtime"].rules,
    },
  },

  {
    name: "mobile/react-hooks",
    files: APP_FILES,
    plugins: { "react-hooks": reactHooks },
    rules: {
      "react-hooks/rules-of-hooks": "error",
      "react-hooks/exhaustive-deps": "error",
    },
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
  testRelaxations,
  formattingOff,
);
