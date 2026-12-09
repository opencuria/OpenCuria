import { beforeEach, describe, expect, it, vi } from "vitest";
import { AppInstaller, appLayout } from "./appInstaller";
import {
  MemoryFileSystem,
  ROOT,
  manifest,
  options,
} from "./appInstaller.fixtures";
import { nth, present } from "../platform/expectations.fixtures";

describe("AppInstaller", () => {
  let fs: MemoryFileSystem;
  let installer: AppInstaller;
  beforeEach(() => {
    fs = new MemoryFileSystem();
    installer = new AppInstaller(fs, () => new Date("2026-11-07T12:00:00Z"));
  });

  it("installs a version and prepares an offline launch", async () => {
    const v1 = manifest(fs, {
      id: "v1",
      number: 1,
      bundle: "bundle-1",
      assets: ["logo"],
    });
    const progress = vi.fn();

    const installed = await installer.install(v1, {
      ...options(),
      workspaceId: "ws-1",
      onProgress: progress,
    });

    expect(installed).toMatchObject({
      appId: "app-1",
      versionId: "v1",
      versionNumber: 1,
      hasIcon: true,
      scope: "https://curia|org|1",
      workspaceId: "ws-1",
    });
    expect(progress).toHaveBeenLastCalledWith({ done: 16, total: 16 });
    const layout = appLayout(ROOT, "app-1");
    expect(fs.files.get(layout.bundle("v1"))).toBe("bundle-1");
    expect([...fs.files.keys()].some((key) => key.endsWith(".part"))).toBe(
      false,
    );
    expect(await installer.installed()).toHaveLength(1);

    const launch = await installer.launchRequest(installed);
    expect(launch).toMatchObject({
      appId: "app-1",
      versionId: "v1",
      orientation: "portrait",
      localAssets: {
        [nth(v1.assets, 0).key]:
          `${layout.assets}/${nth(v1.assets, 0).key}.png`,
      },
      // The companion over the app chats in the app's workspace.
      companion: {
        scope: "https://curia|org|1",
        workspaceId: "ws-1",
        versionName: installed.versionName,
      },
    });
    expect(launch.manifest).toMatchObject({
      id: "v1",
      metadata: {},
      extra: { expoClient: { name: "Todo", orientation: "portrait" } },
    });
    // The native runtime derives every path from the app id.
    expect(launch).not.toHaveProperty("bundlePath");
    expect(launch).not.toHaveProperty("installDir");
    expect(launch).not.toHaveProperty("dataDir");
    expect(launch).not.toHaveProperty("iconPath");
  });

  it("updates by downloading only changed files and removes stale ones", async () => {
    await installer.install(
      manifest(fs, { id: "v1", number: 1, bundle: "b1", assets: ["a", "b"] }),
      options(),
    );
    fs.downloads = [];
    const v2 = manifest(fs, {
      id: "v2",
      number: 2,
      bundle: "b2",
      assets: ["a", "c"],
    });

    const installed = await installer.install(v2, options());

    expect(fs.downloads.sort()).toEqual(["sha-b2", "sha-c"]);
    expect(installed.versionNumber).toBe(2);
    expect(installed.installedAt).toBe("2026-11-07T12:00:00.000Z");
    const layout = appLayout(ROOT, "app-1");
    expect(fs.list(layout.versions)).toEqual(["v2"]);
    expect(fs.list(layout.assets).sort()).toEqual(
      v2.assets.map((asset) => `${asset.key}.png`).sort(),
    );
  });

  it("keeps the installed version when a download is damaged", async () => {
    const v1 = manifest(fs, { id: "v1", number: 1, bundle: "b1", assets: [] });
    await installer.install(v1, options());
    const v2 = manifest(fs, { id: "v2", number: 2, bundle: "b2", assets: [] });
    fs.corrupt.add("sha-b2");

    await expect(installer.install(v2, options())).rejects.toThrow(/damaged/);

    const [current] = await installer.installed();
    expect(current?.versionId).toBe("v1");
    expect(fs.exists(appLayout(ROOT, "app-1").bundle("v1"))).toBe(true);
    expect([...fs.files.keys()].some((key) => key.endsWith(".part"))).toBe(
      false,
    );
  });

  it("stops all downloads before a failed install rejects", async () => {
    const assets = ["a1", "a2", "a3", "a4", "a5", "a6", "a7"];
    const v1 = manifest(fs, { id: "v1", number: 1, bundle: "b1", assets });
    fs.remote.delete(v1.bundle.sha256);
    for (const asset of v1.assets) fs.slow.add(asset.sha256);
    const onProgress = vi.fn();

    await expect(
      installer.install(v1, { ...options(), onProgress }),
    ).rejects.toThrow("404");
    const downloads = fs.downloads.length;
    const reports = onProgress.mock.calls.length;
    await new Promise((done) => setTimeout(done, 30));

    // Nothing keeps downloading or reporting progress after the rejection.
    expect(fs.downloads).toHaveLength(downloads);
    expect(downloads).toBeLessThan(assets.length + 2);
    expect(onProgress).toHaveBeenCalledTimes(reports);
    expect([...fs.files.keys()].some((key) => key.endsWith(".part"))).toBe(
      false,
    );
    expect(await installer.installed()).toEqual([]);
  });

  it("rejects manifests whose ids would escape the app directory", async () => {
    const bad = {
      ...manifest(fs, { id: "v1", number: 1, bundle: "b", assets: [] }),
      version_id: "../../escape",
    };
    await expect(installer.install(bad, options())).rejects.toThrow(
      /Invalid version id/,
    );
    expect(fs.downloads).toEqual([]);
  });

  it("recovers the registry from an interrupted replacement", async () => {
    await installer.install(
      manifest(fs, { id: "v1", number: 1, bundle: "b", assets: [] }),
      options(),
    );
    // Android removes the old file before renaming the new one into place.
    const registry = `${ROOT}/registry.json`;
    fs.files.set(`${registry}.tmp`, present(fs.files.get(registry)));
    fs.files.delete(registry);

    const [recovered] = await new AppInstaller(fs).installed();
    expect(recovered?.versionId).toBe("v1");
  });

  it("keeps apps from the version 2 registry shipped builds write", async () => {
    const app = {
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
      updatedAt: "2026-11-03T10:00:00Z",
      openedAt: "2026-11-04T10:00:00Z",
      hasIcon: false,
    };
    const registry = `${ROOT}/registry.json`;
    fs.files.set(registry, JSON.stringify({ version: 2, apps: [app] }));

    expect(await installer.installed()).toEqual([app]);

    // The next save keeps the format and the existing entry.
    await installer.install(
      {
        ...manifest(fs, { id: "w1", number: 1, bundle: "c", assets: [] }),
        app_id: "app-2",
      },
      options(),
    );
    const saved: unknown = JSON.parse(present(fs.files.get(registry)));
    expect(saved).toHaveProperty("version", 2);
    const apps = await new AppInstaller(fs).installed();
    expect(apps.map((entry) => entry.appId).sort()).toEqual(["app-1", "app-2"]);
  });

  it("never saves over a registry it could not read", async () => {
    await installer.install(
      manifest(fs, { id: "v1", number: 1, bundle: "b", assets: [] }),
      options(),
    );
    const reloaded = new AppInstaller(fs);
    const readText = vi
      .spyOn(fs, "readText")
      .mockRejectedValueOnce(new Error("I/O error"));
    await expect(reloaded.installed()).rejects.toThrow("I/O error");
    readText.mockRestore();

    await reloaded.install(
      {
        ...manifest(fs, { id: "w1", number: 1, bundle: "c", assets: [] }),
        app_id: "app-2",
      },
      options(),
    );
    expect((await reloaded.installed()).map((app) => app.appId).sort()).toEqual(
      ["app-1", "app-2"],
    );
  });

  it("uninstalls an app with its data and survives a reload", async () => {
    const installed = await installer.install(
      manifest(fs, { id: "v1", number: 1, bundle: "b", assets: [] }),
      options(),
    );
    await installer.launchRequest(installed);
    expect(fs.exists(appLayout(ROOT, "app-1").data)).toBe(true);

    await installer.uninstall("app-1");

    expect(fs.exists(appLayout(ROOT, "app-1").app)).toBe(false);
    expect(await new AppInstaller(fs).installed()).toEqual([]);
  });
});
