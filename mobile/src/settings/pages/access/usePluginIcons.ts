import { useEffect, useState } from "react";
import type { Plugin } from "@opencuria/chat-core/plugins";
import type { PluginIconCache, PluginIconSource } from "./pluginIconCache";

/**
 * The cached icons of `plugins` by plugin id, once they are ready;
 * `absolute` turns an `icon_url` into a URL (`client.plugins.iconUrl`).
 */
export function usePluginIcons(
  plugins: readonly Pick<Plugin, "id" | "icon_url">[],
  absolute: (path: string) => string,
  cache: Pick<PluginIconCache, "icons">,
): Record<string, string> {
  const [icons, setIcons] = useState<Record<string, string>>({});
  // Serialized, so the effect runs when the plugins or their icons change.
  const wanted = JSON.stringify(
    plugins.flatMap((plugin) =>
      plugin.icon_url
        ? [{ pluginId: plugin.id, url: absolute(plugin.icon_url) }]
        : [],
    ),
  );
  useEffect(() => {
    let current = true;
    const sources = JSON.parse(wanted) as PluginIconSource[];
    void cache.icons(sources).then((found) => {
      if (current) setIcons(found);
    });
    return () => {
      current = false;
    };
  }, [wanted, cache]);
  return icons;
}
