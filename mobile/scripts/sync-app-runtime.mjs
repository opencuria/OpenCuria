#!/usr/bin/env node
/**
 * Writes the native runtime that apps published by agents can rely on to
 * backend/apps/mobile_apps/runtime.json: the Expo SDK, React Native and every
 * native package of this app with its installed version. The backend checks
 * published builds against it; `sync-app-runtime.test.ts` keeps it in sync.
 *
 * Usage: node mobile/scripts/sync-app-runtime.mjs [--check]
 */
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const mobileRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const require = createRequire(join(mobileRoot, "package.json"));

/**
 * Host-only packages that apps must not depend on. The app runtime hides
 * their native modules from apps (`sync-app-runtime.hostModules.test.ts`):
 * OpenCuria's own modules and tooling, its notifications, and expo-image,
 * which loads any path and shares OpenCuria's image cache.
 */
export const PRIVATE = [
  /^opencuria-/,
  /^expo-dev-/,
  /^expo-widgets$/,
  /^expo-notifications$/,
  /^expo-image$/,
];

/**
 * The native runtime that apps published by agents can rely on.
 * @typedef {{
 *   sdk_version: string;
 *   react_native_version: string;
 *   packages: Record<string, string>;
 * }} AppRuntime
 */

/**
 * Installed directory of a dependency, as Node would resolve it from mobile:
 * the first of `bases` (node_modules folders) that holds its package.json.
 * @param {string} name
 * @param {readonly string[]} [bases]
 * @returns {string}
 */
export function packageDir(name, bases = require.resolve.paths(name) ?? []) {
  for (const base of bases) {
    const dir = join(base, name);
    if (existsSync(join(dir, "package.json"))) return dir;
  }
  throw new Error(`${name} is not installed; run npm ci first.`);
}

/** @param {string} dir */
function hasNativeCode(dir) {
  return ["android", "ios", "apple", "expo-module.config.json"].some((entry) =>
    existsSync(join(dir, entry)),
  );
}

/**
 * The runtime of an app with `dependencies`, installed where `dirOf` finds
 * them: React, React Native and every other dependency with native code
 * that is not host-only.
 * @param {Record<string, string>} dependencies
 * @param {(name: string) => string} dirOf
 * @returns {AppRuntime}
 */
export function appRuntimeOf(dependencies, dirOf) {
  /** @type {(name: string) => string} */
  const version = (name) =>
    JSON.parse(readFileSync(join(dirOf(name), "package.json"), "utf8")).version;
  /** @type {Record<string, string>} */
  const packages = {};
  for (const name of Object.keys(dependencies).sort()) {
    if (PRIVATE.some((pattern) => pattern.test(name))) continue;
    const core = name === "react" || name === "react-native";
    if (core || hasNativeCode(dirOf(name))) packages[name] = version(name);
  }
  const sdk = version("expo").split(".")[0];
  return {
    sdk_version: `${sdk}.0.0`,
    react_native_version: version("react-native"),
    packages,
  };
}

/** @returns {AppRuntime} */
export function computeAppRuntime() {
  const manifest = JSON.parse(
    readFileSync(join(mobileRoot, "package.json"), "utf8"),
  );
  return appRuntimeOf(manifest.dependencies, (name) => packageDir(name));
}

/**
 * @param {AppRuntime} runtime
 * @returns {string}
 */
export function serializeAppRuntime(runtime) {
  return `${JSON.stringify(runtime, null, 2)}\n`;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const target = resolve(
    mobileRoot,
    "../backend/apps/mobile_apps/runtime.json",
  );
  const next = serializeAppRuntime(computeAppRuntime());
  const current = existsSync(target) ? readFileSync(target, "utf8") : "";
  if (process.argv.includes("--check")) {
    if (current !== next) {
      process.stderr.write(
        "runtime.json is stale; run node mobile/scripts/sync-app-runtime.mjs\n",
      );
      process.exit(1);
    }
  } else if (current !== next) {
    writeFileSync(target, next);
    process.stdout.write(`Updated ${target}\n`);
  }
}
