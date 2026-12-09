import { beforeEach, describe, expect, it, vi } from "vitest";
import { AppInstaller, appLayout } from "./appInstaller";
import {
  MemoryFileSystem,
  ROOT,
  manifest,
  options,
} from "./appInstaller.fixtures";
import { nth, present } from "../platform/expectations.fixtures";

let fs: MemoryFileSystem;
let installer: AppInstaller;

beforeEach(() => {
  fs = new MemoryFileSystem();
  installer = new AppInstaller(fs);
});

describe("app downloads", () => {
  it("report their progress from nothing to every byte", async () => {
    const onProgress = vi.fn();
    const v1 = manifest(fs, {
      id: "v1",
      number: 1,
      bundle: "bundle",
      assets: ["logo"],
    });
    await installer.install(v1, { ...options(), onProgress });
    // bundle, logo and icon: 6 + 4 + 4 bytes.
    expect(onProgress).toHaveBeenCalledTimes(4);
    expect(onProgress).toHaveBeenNthCalledWith(1, { done: 0, total: 14 });
    expect(onProgress).toHaveBeenLastCalledWith({ done: 14, total: 14 });
  });

  it("report no progress once a download failed", async () => {
    const v1 = manifest(fs, {
      id: "v1",
      number: 1,
      bundle: "bundle",
      assets: ["a1", "a2", "a3"],
    });
    fs.remote.delete(v1.bundle.sha256);
    for (const asset of v1.assets) fs.slow.add(asset.sha256);
    const onProgress = vi.fn();
    await expect(
      installer.install(v1, { ...options(), onProgress }),
    ).rejects.toThrow("404");
    // bundle, three assets and icon: 6 + 3 * 2 + 4 bytes.
    expect(onProgress.mock.calls).toEqual([[{ done: 0, total: 16 }]]);
  });

  it("refuse a file damaged at the same size", async () => {
    const v1 = manifest(fs, {
      id: "v1",
      number: 1,
      bundle: "bundle",
      assets: [],
    });
    fs.rotated.add(v1.bundle.sha256);
    await expect(installer.install(v1, options())).rejects.toThrow(
      "A downloaded file was damaged; try again.",
    );
    expect(await installer.installed()).toEqual([]);
  });

  it("fetch again a file in place whose content changed at the same size", async () => {
    const v1 = manifest(fs, {
      id: "v1",
      number: 1,
      bundle: "bundle",
      assets: ["logo"],
    });
    await installer.install(v1, options());
    const asset = nth(v1.assets, 0);
    const target = appLayout(ROOT, "app-1").asset(asset.key, "png");
    fs.files.set(target, "lgoo");
    fs.downloads = [];

    await installer.install(v1, options());

    expect(fs.downloads).toEqual([asset.sha256]);
    expect(present(fs.files.get(target))).toBe("logo");
  });

  it("install a version without an icon", async () => {
    const v1 = {
      ...manifest(fs, { id: "v1", number: 1, bundle: "bundle", assets: [] }),
      icon: null,
    };
    const installed = await installer.install(v1, options());
    expect(installed.hasIcon).toBe(false);
    expect(fs.downloads).toEqual([v1.bundle.sha256]);
  });
});
