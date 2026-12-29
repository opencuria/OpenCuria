import React from "react";
import {
  PLUGIN_ORIGINS,
  pluginsOfOrigin,
  type PluginOrigin,
} from "@opencuria/chat-core/plugins";
import type { NativeFormSection } from "../../../ui/NativeForm.types";
import { route } from "../../routes";
import { loadFailure, refreshError, withFooter } from "../../sections";
import { useSettings, useSettingsNavigation } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { pluginIconCache } from "./pluginIconCache";
import { SvgRasterizer } from "./SvgRasterizer";
import { usePluginIcons } from "./usePluginIcons";
import { pluginSummary } from "./plugins";
import { usePlugins } from "./resources";
import { openPluginEditor } from "./usePluginDraft";

const SECTION_TITLES: Record<PluginOrigin, string> = {
  catalog: "Integrations",
  core: "Integrations",
  personal: "Your plugins",
  organization: "Organization",
};

/** OpenCuria's integrations, then the user's own and the organization's plugins. */
export function PluginsPage(): React.JSX.Element {
  const { client, resources, isAdmin } = useSettings();
  const navigation = useSettingsNavigation();
  const plugins = usePlugins();
  const icons = usePluginIcons(
    plugins.data ?? [],
    client.plugins.iconUrl,
    pluginIconCache(),
  );
  const origins: NativeFormSection[] = PLUGIN_ORIGINS.map((origin) => ({
    id: origin,
    title: SECTION_TITLES[origin],
    rows: pluginsOfOrigin(plugins.data ?? [], origin).map((plugin) => {
      const summary = pluginSummary(plugin, isAdmin);
      return {
        kind: "item" as const,
        id: `plugin-${plugin.id}`,
        testID: `plugin-${plugin.id}`,
        title: plugin.name,
        subtitle: summary.text || undefined,
        subtitleTone: summary.tone,
        symbol: "puzzlepiece.extension" as const,
        tile: true,
        image: icons[plugin.id],
        onPress: () => {
          navigation.push(route("plugin", plugin.id));
        },
      };
    }),
  })).filter((section) => section.rows.length);
  const sections = withFooter(origins, "Enable plugins per workspace.");
  const failure = plugins.data ? undefined : loadFailure("plugins", plugins);
  const create = {
    title: "New plugin",
    symbol: "plus" as const,
    onPress: () => {
      openPluginEditor(resources, navigation, null);
    },
  };
  return (
    <>
      <SettingsPage
        title="Plugins"
        sections={
          failure ? [] : [...refreshError("plugins", plugins), ...sections]
        }
        loading={!plugins.data && !plugins.error}
        onRefresh={plugins.reload}
        empty={
          failure ?? {
            title: "No plugins yet",
            description:
              "Plugins add skills and tools to your agents. Create one, or ask an agent to build one for you.",
            symbol: "puzzlepiece.extension",
            action: { ...create, testID: "empty-new-plugin" },
          }
        }
        primaryAction={{ ...create, testID: "new-plugin" }}
        testID="settings-plugins"
      />
      <SvgRasterizer />
    </>
  );
}
