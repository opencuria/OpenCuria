import { beforeEach, describe, expect, it } from "vitest";
import type { AppManifest } from "@opencuria/client/types/apps";
import { AppInstaller } from "./appInstaller";
import {
  MemoryFileSystem,
  ROOT,
  appPaths,
  manifest,
  options,
} from "./appInstaller.fixtures";
import { nth } from "../platform/expectations.fixtures";

let fs: MemoryFileSystem;
let installer: AppInstaller;

beforeEach(() => {
  fs = new MemoryFileSystem();
  installer = new AppInstaller(fs, () => new Date("2026-11-07T12:00:00Z"));
});

/** Version 1 of app-1 with one asset; `expo` replaces its Expo config. */
function v1(expo?: Record<string, unknown>): AppManifest {
  const version = manifest(fs, {
    id: "v1",
    number: 1,
    bundle: "bundle-1",
    assets: ["logo"],
  });
  return expo ? { ...version, expo_config: expo } : version;
}

/** The launch request of `version` once installed. */
async function launchOf(version: AppManifest) {
  return installer.launchRequest(await installer.install(version, options()));
}

describe("app layout", () => {
  it("puts every file where the native runtime derives it from the app id", async () => {
    const version = v1();
    const asset = nth(version.assets, 0);
    const bare = { ...asset, key: "kbare", extension: "" };
    const installed = await installer.install(
      { ...version, assets: [asset, bare] },
      options(),
    );
    const request = await installer.launchRequest(installed);

    const app = `${ROOT}/app-1`;
    expect(fs.files.get(`${app}/versions/v1/index.bundle`)).toBe("bundle-1");
    expect(fs.exists(`${app}/versions/v1/manifest.json`)).toBe(true);
    expect(fs.files.get(`${app}/icon.png`)).toBe("icon");
    expect(installer.iconUri(installed)).toBe(`${app}/icon.png`);
    expect(fs.exists(`${app}/data`)).toBe(true);
    expect(fs.files.get(`${app}/assets/kbare`)).toBe("logo");
    expect(request.localAssets).toEqual({
      [asset.key]: `${app}/assets/${asset.key}.png`,
      kbare: `${app}/assets/kbare`,
    });
  });
});

describe("app manifests", () => {
  const long = "a".repeat(65);
  it.each([
    [
      "app id",
      { app_id: "../registry" },
      "Invalid app id in the app manifest.",
    ],
    ["app id", { app_id: long }, "Invalid app id in the app manifest."],
    [
      "version id",
      { version_id: "v1/../../escape" },
      "Invalid version id in the app manifest.",
    ],
    [
      "asset key",
      { key: "k1/../../icon" },
      "Invalid asset in the app manifest.",
    ],
    [
      "asset type",
      { extension: "png/../x" },
      "Invalid asset type in the app manifest.",
    ],
    [
      "asset type",
      { extension: "p".repeat(17) },
      "Invalid asset type in the app manifest.",
    ],
  ])(
    "refuses a %s that could leave the app's directory: %j",
    async (_what, change: Record<string, string>, message) => {
      const version = v1();
      const asset = nth(version.assets, 0);
      const bad =
        "key" in change || "extension" in change
          ? { ...version, assets: [{ ...asset, ...change }] }
          : { ...version, ...change };
      await expect(installer.install(bad, options())).rejects.toThrow(message);
      expect(fs.downloads).toEqual([]);
      expect(fs.files.size).toBe(0);
    },
  );

  it("installs an asset without a file type under its bare key", async () => {
    const version = v1();
    const asset = { ...nth(version.assets, 0), extension: "" };
    const launch = await launchOf({ ...version, assets: [asset] });
    expect(launch.localAssets).toEqual({
      [asset.key]: `${ROOT}/app-1/assets/${asset.key}`,
    });
  });
});

describe("app launches", () => {
  it("open the bundle with the app's Expo config as an updates manifest", async () => {
    const expo = { name: "Todo", backgroundColor: "#102030" };
    const launch = await launchOf(v1(expo));
    expect(launch.manifest).toEqual({
      id: "v1",
      createdAt: "2026-11-07T10:00:00Z",
      runtimeVersion: "57.0.0",
      launchAsset: {
        key: "bundle",
        contentType: "application/javascript",
        url: `${ROOT}/app-1/versions/v1/index.bundle`,
      },
      assets: [],
      metadata: {},
      // Expo keeps an app's storage apart by its scope key.
      extra: { expoClient: expo, scopeKey: "@opencuria/todo" },
    });
    expect(launch.backgroundColor).toBe("#102030");
  });

  it.each([
    ["portrait", "portrait"],
    ["landscape", "landscape"],
    ["sideways", "default"],
    [undefined, "default"],
  ])("turn the orientation %j into %j", async (orientation, expected) => {
    const launch = await launchOf(v1({ name: "Todo", orientation }));
    expect(launch.orientation).toBe(expected);
  });

  it.each(["", 0x102030, null])(
    "leave out the background color %j",
    async (backgroundColor) => {
      const launch = await launchOf(v1({ name: "Todo", backgroundColor }));
      expect(launch).not.toHaveProperty("backgroundColor");
    },
  );

  it("refuse an app whose bundle went missing", async () => {
    const installed = await installer.install(v1(), options());
    fs.remove(appPaths("app-1").bundle("v1"));
    await expect(installer.launchRequest(installed)).rejects.toThrow(
      "Todo is incomplete; install it again.",
    );
  });

  it("show the icon of an app that has one", async () => {
    const installed = await installer.install(v1(), options());
    expect(installer.iconUri(installed)).toBe(`${ROOT}/app-1/icon.png`);
    expect(installer.iconUri({ ...installed, hasIcon: false })).toBeNull();
  });
});
