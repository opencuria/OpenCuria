import { renderHook, waitFor } from "@testing-library/react-native";
import type { Plugin } from "@opencuria/chat-core/plugins";
import type { PluginIconCache } from "./pluginIconCache";
import { usePluginIcons } from "./usePluginIcons";

type IconPlugin = Pick<Plugin, "id" | "icon_url">;

const absolute = (path: string) => `https://curia.test${path}`;

describe("usePluginIcons", () => {
  it("asks the cache for the icons of plugins that have one", async () => {
    const icons = jest.fn((...sources: unknown[]) =>
      Promise.resolve(
        sources.length ? { notion: "file:///cache/notion.png" } : {},
      ),
    );
    const cache: Pick<PluginIconCache, "icons"> = { icons };
    const plugins: IconPlugin[] = [
      { id: "notion", icon_url: "/plugins/icons/abc/" },
      { id: "plain", icon_url: null },
    ];

    const { result, rerender } = renderHook(
      ({ list }: { list: IconPlugin[] }) =>
        usePluginIcons(list, absolute, cache),
      { initialProps: { list: plugins } },
    );

    const loaded = () => {
      expect(result.current).toEqual({ notion: "file:///cache/notion.png" });
    };
    await waitFor(loaded);
    expect(icons).toHaveBeenCalledWith([
      { pluginId: "notion", url: "https://curia.test/plugins/icons/abc/" },
    ]);
    rerender({ list: [...plugins] });
    expect(icons).toHaveBeenCalledTimes(1);
  });
});
