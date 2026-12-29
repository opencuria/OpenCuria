import { beforeEach, describe, expect, it, vi } from "vitest";
import { Directory, File } from "expo-file-system";
import {
  __files,
  __setDownload,
} from "../../../platform/test-mocks/expo-file-system";
import { PluginIconCache, pluginIconCache } from "./pluginIconCache";
import { attachSvgRasterizer, nextSvgJob } from "./svgRaster";

const ROOT = "file:///cache/opencuria-plugin-icons";
const HASH = "a".repeat(64);
const URL = `https://curia.test/api/v1/plugins/icons/${HASH}/`;
const SVG_HASH = "c".repeat(64);
const SVG_URL = `https://curia.test/api/v1/plugins/icons/${SVG_HASH}/`;

function cache(shrinks = true) {
  const shrink = vi.fn((source: File, target: File) => {
    if (!shrinks) return Promise.resolve(false);
    target.create();
    target.write(`small:${source.uri}`);
    return Promise.resolve(true);
  });
  const download = vi.fn((url: string, target: File) => {
    target.create();
    target.write(`icon:${url}`);
    return Promise.resolve();
  });
  return {
    shrink,
    download,
    icons: new PluginIconCache(new Directory(ROOT), shrink, download),
  };
}

describe("PluginIconCache", () => {
  beforeEach(() => {
    __files.clear();
  });

  it("downloads each icon once, names it by its hash and drops the original", async () => {
    const { icons, download, shrink } = cache();

    const found = await icons.icons([
      { pluginId: "notion", url: URL },
      { pluginId: "copy", url: URL },
    ]);

    expect(found).toEqual({
      notion: `${ROOT}/${HASH}.png`,
      copy: `${ROOT}/${HASH}.png`,
    });
    expect(download).toHaveBeenCalledTimes(1);
    expect(shrink).toHaveBeenCalledTimes(1);
    expect(await new File(`${ROOT}/${HASH}.png`).text()).toBe(
      `small:${ROOT}/${HASH}.download`,
    );
    expect(new File(`${ROOT}/${HASH}.download`).exists).toBe(false);
  });

  it("leaves the symbol for icons it cannot use", async () => {
    const undecodable = cache(false);
    expect(
      await undecodable.icons.icons([{ pluginId: "svg", url: URL }]),
    ).toEqual({});

    const failing = cache();
    failing.download.mockRejectedValueOnce(new Error("offline"));
    expect(await failing.icons.icons([{ pluginId: "x", url: URL }])).toEqual(
      {},
    );
    expect(
      await failing.icons.icons([
        { pluginId: "odd", url: "https://curia.test/elsewhere.png" },
      ]),
    ).toEqual({});
  });

  it("downloads public icons and shares one cache", async () => {
    __setDownload((url) => `icon:${url}`);
    const shared = pluginIconCache();

    expect(pluginIconCache()).toBe(shared);
    expect(await shared.icons([{ pluginId: "notion", url: URL }])).toEqual({
      notion: `file:///cache/opencuria-plugin-icons/${HASH}.png`,
    });
  });

  it("shrinks raster icons and draws SVG icons with the rasterizer", async () => {
    const bodies: Record<string, string> = {
      [URL]: "\u0089PNG",
      [SVG_URL]:
        '  <svg xmlns="http://www.w3.org/2000/svg"><path d="M0 0"/></svg>',
    };
    const icons = new PluginIconCache(
      new Directory(ROOT),
      undefined,
      (url, target) => {
        target.create();
        target.write(bodies[url] ?? "");
        return Promise.resolve();
      },
    );

    expect(await icons.icons([{ pluginId: "png", url: URL }])).toEqual({
      png: `${ROOT}/${HASH}.png`,
    });
    // Without a mounted rasterizer an SVG keeps the row's symbol.
    expect(await icons.icons([{ pluginId: "svg", url: SVG_URL }])).toEqual({});

    const detach = attachSvgRasterizer(() => {
      const job = nextSvgJob();
      job?.resolve(
        job.pixels === 144 && job.xml.includes("<path") ? "cG5n" : null,
      );
    });
    try {
      expect(await icons.icons([{ pluginId: "svg", url: SVG_URL }])).toEqual({
        svg: `${ROOT}/${SVG_HASH}.png`,
      });
    } finally {
      detach();
    }
    // Written as the PNG bytes the base64 stands for.
    expect(await new File(`${ROOT}/${SVG_HASH}.png`).text()).toBe("png");
  });
});
