import { readFileSync } from "node:fs";
import { strykerConfig } from "./stryker.shared.mjs";

const RUNTIME_SPEC = "mobile/scripts/sync-app-runtime.mjs";

/**
 * `file` up to the line before the first line that starts with `marker`, as a
 * Stryker mutate range.
 * @param {string} file
 * @param {string} marker
 * @returns {string}
 */
function linesBefore(file, marker) {
  const lines = readFileSync(new URL(file, import.meta.url), "utf8").split(
    "\n",
  );
  const end = lines.findIndex((line) => line.startsWith(marker));
  if (end < 1) throw new Error(`${file} has no line starting with ${marker}`);
  return `${file}:1-${String(end)}`;
}

// Apps published by agents: the installer that keeps every app inside its own
// directory and verifies its files, the links that open an app, the native
// packages apps may use (the host-only list of the runtime spec) and the
// secure storage of the signed-in session; and the parsers of the messages the
// desktop viewer page sends (untrusted input). The runtime spec script's CLI
// entry is left out: it runs as its own process, where Stryker cannot switch
// mutants on (CI runs it as `sync-app-runtime.mjs --check`).
export default strykerConfig({
  name: "mobile",
  vitestConfig: "mobile/vitest.config.ts",
  mutate: [
    "mobile/src/apps/appInstaller.ts",
    "mobile/src/apps/appLinks.ts",
    "mobile/src/platform/storage.ts",
    "mobile/src/tools/desktop/viewerBridge.ts",
    linesBefore(RUNTIME_SPEC, "if (process.argv[1] === "),
  ],
  tests: [
    "mobile/src/apps/appInstaller{,.*}.test.ts",
    "mobile/src/apps/appLinks{,.*}.test.ts",
    "mobile/src/platform/storage{,.*}.test.ts",
    "mobile/src/tools/desktop/viewerBridge{,.*}.test.ts",
    "mobile/scripts/sync-app-runtime{,.*}.test.ts",
  ],
  sandbox: [
    "backend/apps/mobile_apps/runtime.json",
    "mobile/modules",
    "mobile/package.json",
    "mobile/scripts",
    "mobile/src",
    "mobile/tsconfig.json",
    "mobile/vitest.config.ts",
    // The mobile tests use chat-core's and the client's sources (aliases).
    "packages/tsconfig.base.json",
    "packages/chat-core",
    "packages/client",
  ],
  exclude: [
    "/packages/*/coverage",
    "/mobile/modules/*/Vendor",
    "/mobile/modules/*/cpp",
    "/mobile/modules/*/android/build",
    "/mobile/modules/*/android/.cxx",
    "/mobile/modules/*/android/src/main/jniLibs",
    "/mobile/modules/*/android/src/main/assets",
  ],
  floor: 96,
});
