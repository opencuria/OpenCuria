import { beforeEach, describe, expect, it, vi } from "vitest";
import type { AppManifest } from "@opencuria/client/types/apps";
import { AppInstaller, appLayout, type InstalledApp } from "./appInstaller";
import {
  MemoryFileSystem,
  ROOT,
  manifest,
  options,
} from "./appInstaller.fixtures";

const REGISTRY = `${ROOT}/registry.json`;

let fs: MemoryFileSystem;
let installer: AppInstaller;
let now: Date;

beforeEach(() => {
  fs = new MemoryFileSystem();
  now = new Date("2026-11-07T12:00:00Z");
  installer = new AppInstaller(fs, () => now);
});

/** Version `number` of `appId`, published as `v<number>`. */
function version(appId: string, number: number, icon = true): AppManifest {
  const published = {
    ...manifest(fs, {
      id: `${appId}-v${String(number)}`,
      number,
      bundle: `${appId}-bundle-${String(number)}`,
      assets: [],
    }),
    app_id: appId,
  };
  return icon ? published : { ...published, icon: null };
}

/** Install `published` at `time`. */
function installAt(
  time: string,
  published: AppManifest,
  extra: { workspaceId?: string } = {},
): Promise<InstalledApp> {
  now = new Date(time);
  return installer.install(published, { ...options(), ...extra });
}

/** The installed apps as a fresh installer reads them from the device. */
function reloaded(): Promise<InstalledApp[]> {
  return new AppInstaller(fs).installed();
}

const STORED_APP = {
  appId: "app-1",
  scope: "s",
  name: "Todo",
  slug: "todo",
  versionId: "v1",
  versionNumber: 1,
  versionName: "1.0.0",
  sdkVersion: "57.0.0",
  publishedAt: "2026-11-01T10:00:00Z",
  installedAt: "2026-11-02T10:00:00Z",
  updatedAt: "2026-11-02T10:00:00Z",
  hasIcon: false,
};

describe("installed apps registry", () => {
  it.each([
    JSON.stringify({ version: 1, apps: [STORED_APP] }),
    JSON.stringify({ apps: [STORED_APP] }),
    JSON.stringify({ version: 2, apps: "app-1" }),
    "null",
    "not json",
  ])("reads no apps from the registry %s", async (text) => {
    fs.files.set(REGISTRY, text);
    expect(await installer.installed()).toEqual([]);
  });

  it("falls back to the staged registry when the registry is damaged", async () => {
    fs.files.set(REGISTRY, "{ half written");
    fs.files.set(
      `${REGISTRY}.tmp`,
      JSON.stringify({ version: 2, apps: [STORED_APP] }),
    );
    expect(await installer.installed()).toEqual([STORED_APP]);
  });

  it("lists the most recently installed app first", async () => {
    fs.files.set(
      REGISTRY,
      JSON.stringify({
        version: 2,
        apps: [
          { ...STORED_APP, appId: "old" },
          { ...STORED_APP, appId: "new", installedAt: "2026-11-05T10:00:00Z" },
          { ...STORED_APP, appId: "mid", installedAt: "2026-11-03T10:00:00Z" },
        ],
      }),
    );
    const apps = await installer.installed();
    expect(apps.map((app) => app.appId)).toEqual(["new", "mid", "old"]);
  });

  it("tells subscribers about every change until they unsubscribe", async () => {
    const listener = vi.fn();
    const failing = vi.fn(() => {
      throw new Error("listener failed");
    });
    const unsubscribe = installer.subscribe(listener);
    installer.subscribe(failing);
    await installAt("2026-11-07T12:00:00Z", version("app-1", 1));
    await installer.markOpened("app-1");
    await installer.markOpened("unknown");
    await installer.uninstall("app-1");
    expect(listener).toHaveBeenCalledTimes(3);
    expect(failing).toHaveBeenCalledTimes(3);

    unsubscribe();
    await installAt("2026-11-07T13:00:00Z", version("app-1", 1));
    expect(listener).toHaveBeenCalledTimes(3);
    expect(failing).toHaveBeenCalledTimes(4);
  });

  it("remembers when an app was opened, only for that app", async () => {
    await installAt("2026-11-07T12:00:00Z", version("app-1", 1));
    await installAt("2026-11-07T13:00:00Z", version("app-2", 1));
    now = new Date("2026-11-08T09:00:00Z");
    await installer.markOpened("app-1");
    const registry = fs.files.get(REGISTRY);
    const listener = vi.fn();
    installer.subscribe(listener);
    await installer.markOpened("unknown");
    expect(fs.files.get(REGISTRY)).toBe(registry);
    expect(listener).not.toHaveBeenCalled();

    const apps = await reloaded();
    expect(apps.find((app) => app.appId === "app-1")?.openedAt).toBe(
      "2026-11-08T09:00:00.000Z",
    );
    expect(apps.find((app) => app.appId === "app-2")).not.toHaveProperty(
      "openedAt",
    );
  });

  it("keeps the first install, the last opening and the workspace across updates", async () => {
    await installAt("2026-11-07T12:00:00Z", version("app-1", 1), {
      workspaceId: "ws-1",
    });
    await installAt("2026-11-07T13:00:00Z", version("app-2", 1));
    now = new Date("2026-11-08T09:00:00Z");
    await installer.markOpened("app-1");

    const updated = await installAt(
      "2026-11-09T10:00:00Z",
      version("app-1", 2),
    );

    expect(updated).toMatchObject({
      versionId: "app-1-v2",
      installedAt: "2026-11-07T12:00:00.000Z",
      updatedAt: "2026-11-09T10:00:00.000Z",
      openedAt: "2026-11-08T09:00:00.000Z",
      workspaceId: "ws-1",
    });
    expect((await reloaded()).map((app) => app.appId).sort()).toEqual([
      "app-1",
      "app-2",
    ]);
  });

  it("forgets the icon of an update without one", async () => {
    await installAt("2026-11-07T12:00:00Z", version("app-1", 1));
    const icon = appLayout(ROOT, "app-1").icon;
    expect(fs.exists(icon)).toBe(true);

    const updated = await installAt(
      "2026-11-08T12:00:00Z",
      version("app-1", 2, false),
    );

    expect(updated.hasIcon).toBe(false);
    expect(fs.exists(icon)).toBe(false);
  });

  it("uninstalls one app and keeps the others", async () => {
    await installAt("2026-11-07T12:00:00Z", version("app-1", 1));
    await installAt("2026-11-07T13:00:00Z", version("app-2", 1));
    await installer.uninstall("app-1");
    expect((await reloaded()).map((app) => app.appId)).toEqual(["app-2"]);
    expect(fs.exists(appLayout(ROOT, "app-1").app)).toBe(false);
    expect(fs.exists(appLayout(ROOT, "app-2").bundle("app-2-v1"))).toBe(true);
  });

  it("refuses to uninstall by a path", async () => {
    await installAt("2026-11-07T12:00:00Z", version("app-1", 1));
    await expect(installer.uninstall("../opencuria-apps")).rejects.toThrow(
      "Invalid app id in the app manifest.",
    );
    expect(await reloaded()).toHaveLength(1);
  });
});
