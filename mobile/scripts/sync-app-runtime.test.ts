import {
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import {
  PRIVATE,
  appRuntimeOf,
  computeAppRuntime,
  packageDir,
  serializeAppRuntime,
} from "./sync-app-runtime.mjs";

const RUNTIME = new URL(
  "../../backend/apps/mobile_apps/runtime.json",
  import.meta.url,
);

describe("app runtime spec", () => {
  it("matches the native modules this app ships", () => {
    // Run `node mobile/scripts/sync-app-runtime.mjs` after dependency changes.
    expect(readFileSync(RUNTIME, "utf8")).toBe(
      serializeAppRuntime(computeAppRuntime()),
    );
  });

  it("offers no library that hands OpenCuria's data to an app", () => {
    // They read, copy, print, capture or share any path or URI natively, or
    // show OpenCuria's notifications (runtime README).
    const { packages } = JSON.parse(readFileSync(RUNTIME, "utf8")) as {
      packages: Record<string, string>;
    };
    for (const name of [
      "expo-sqlite",
      "@shopify/react-native-skia",
      "expo-gl",
      "expo-image",
      "expo-print",
      "expo-media-library",
      "expo-contacts",
      "expo-intent-launcher",
      "expo-mail-composer",
      "expo-sms",
      "expo-video-thumbnails",
      "expo-notifications",
      "react-native-view-shot",
    ])
      expect(Object.keys(packages)).not.toContain(name);
  });
});

const folders: string[] = [];

afterEach(() => {
  for (const folder of folders.splice(0))
    rmSync(folder, { recursive: true, force: true });
});

/**
 * A node_modules folder with `packages` installed: name -> version and the
 * folders or files that mark native code (`android`, `ios`, `apple`,
 * `expo-module.config.json`).
 */
function nodeModules(
  packages: Record<string, [version: string, ...native: string[]]>,
): string {
  const root = mkdtempSync(join(tmpdir(), "app-runtime-"));
  folders.push(root);
  for (const [name, [version, ...native]] of Object.entries(packages)) {
    const dir = join(root, name);
    mkdirSync(dir, { recursive: true });
    writeFileSync(join(dir, "package.json"), JSON.stringify({ name, version }));
    for (const entry of native)
      if (entry.endsWith(".json")) writeFileSync(join(dir, entry), "{}");
      else mkdirSync(join(dir, entry));
  }
  return root;
}

describe("app runtime of a dependency list", () => {
  it("offers React, React Native and the native packages that are not host-only", () => {
    const root = nodeModules({
      "zeta-maps": ["2.1.0", "android"],
      expo: ["57.0.30", "expo-module.config.json"],
      "react-native": ["0.83.1", "android", "ios"],
      react: ["19.2.0"],
      "js-only": ["1.0.0"],
      "opencuria-push": ["0.1.0", "android", "ios"],
      "expo-image": ["57.0.5", "android"],
      "with-ios": ["1.0.0", "ios"],
      "with-apple": ["1.0.1", "apple"],
      "with-config": ["1.0.2", "expo-module.config.json"],
    });
    const dependencies = Object.fromEntries(
      [
        "zeta-maps",
        "expo",
        "react-native",
        "react",
        "js-only",
        "opencuria-push",
        "expo-image",
        "with-ios",
        "with-apple",
        "with-config",
      ].map((name) => [name, "*"]),
    );

    const runtime = appRuntimeOf(dependencies, (name) => join(root, name));

    expect(runtime).toEqual({
      sdk_version: "57.0.0",
      react_native_version: "0.83.1",
      packages: {
        expo: "57.0.30",
        react: "19.2.0",
        "react-native": "0.83.1",
        "with-apple": "1.0.1",
        "with-config": "1.0.2",
        "with-ios": "1.0.0",
        "zeta-maps": "2.1.0",
      },
    });
    // runtime.json lists them in this order whatever package.json's is.
    expect(Object.keys(runtime.packages)).toEqual(
      Object.keys(runtime.packages).sort(),
    );
  });

  it("keeps exactly OpenCuria's modules and the host-only packages back", () => {
    const hostOnly = (name: string) =>
      PRIVATE.some((pattern) => pattern.test(name));
    for (const name of [
      "opencuria-push",
      "expo-dev-client",
      "expo-dev-menu",
      "expo-widgets",
      "expo-notifications",
      "expo-image",
    ])
      expect(hostOnly(name), name).toBe(true);
    for (const name of [
      "react-native-opencuria-maps",
      "my-expo-dev-tools",
      "expo-widgets-kit",
      "my-expo-widgets",
      "expo-notifications-banner",
      "rn-expo-notifications",
      "react-native-expo-image",
      "expo-image-picker",
    ])
      expect(hostOnly(name), name).toBe(false);
  });

  it("finds a dependency in the first node_modules that holds its package.json", () => {
    const incomplete = nodeModules({});
    mkdirSync(join(incomplete, "maps"));
    const installed = nodeModules({ maps: ["1.0.0"] });
    expect(packageDir("maps", [incomplete, installed])).toBe(
      join(installed, "maps"),
    );
    expect(() => packageDir("maps", [incomplete])).toThrow(
      "maps is not installed; run npm ci first.",
    );
  });

  it("finds no directory for a Node built-in, which has no node_modules to search", () => {
    expect(() => packageDir("fs")).toThrow(
      "fs is not installed; run npm ci first.",
    );
  });
});
