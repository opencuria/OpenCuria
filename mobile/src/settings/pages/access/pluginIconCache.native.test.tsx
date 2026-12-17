import { File } from "expo-file-system";
import { pluginIconCache } from "./pluginIconCache";

jest.mock("expo-file-system", () =>
  jest.requireActual<object>("../../../platform/test-mocks/expo-file-system"),
);
jest.mock("../../../apps/appIcons", () => ({
  shrinkIcon: (
    source: string,
    target: { create: () => void; write: (text: string) => void },
  ) => {
    target.create();
    target.write(`small:${source}`);
    return Promise.resolve(true);
  },
}));

const files = jest.requireMock<{
  __setDownload: (handler: (url: string) => string) => void;
}>("expo-file-system");

const HASH = "b".repeat(64);

describe("pluginIconCache", () => {
  it("downloads, shrinks and keeps a public icon in the app cache", async () => {
    files.__setDownload((url) => `png:${url}`);
    const cache = pluginIconCache();

    const icons = await cache.icons([
      {
        pluginId: "linear",
        url: `https://curia.test/api/v1/plugins/icons/${HASH}/`,
      },
    ]);

    expect(pluginIconCache()).toBe(cache);
    expect(icons).toEqual({
      linear: `file:///cache/opencuria-plugin-icons/${HASH}.png`,
    });
    expect(new File(icons["linear"] ?? "").exists).toBe(true);
  });
});
