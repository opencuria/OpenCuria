import React, { useState } from "react";
import { Alert } from "react-native";
import {
  canTogglePlugin,
  pluginAvailability,
  type Plugin,
} from "@opencuria/chat-core/plugins";
import type {
  NativeFormRow,
  NativeFormSection,
} from "../../../ui/NativeForm.types";
import { showToast } from "../../../ui/toast";
import { errorMessage } from "../../../state/errors";
import { route } from "../../routes";
import { loadFailure } from "../../sections";
import { useSettings, useSettingsNavigation } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { mcpServerSubtitle, requirementSubtitle } from "./plugins";
import { usePlugins } from "./resources";
import { openPluginEditor } from "./usePluginDraft";

type PluginBusy = "available" | "delete" | null;

/** Releasing for the organization and deleting; the composer then reloads skills. */
function usePluginActions(plugin: Plugin | undefined) {
  const { client, refreshWorkspaces } = useSettings();
  const navigation = useSettingsNavigation();
  const plugins = usePlugins();
  const [busy, setBusy] = useState<PluginBusy>(null);
  const failed = (title: string, cause: unknown) => {
    showToast({
      title,
      message: errorMessage(cause, "Please try again."),
      tone: "error",
    });
  };
  const setAvailable = async (target: Plugin, available: boolean) => {
    setBusy("available");
    try {
      const saved = await client.plugins.setActive(target.id, available);
      plugins.set((current) =>
        (current ?? []).map((entry) => (entry.id === saved.id ? saved : entry)),
      );
      // The composer offers the skills of available plugins.
      void refreshWorkspaces();
    } catch (cause) {
      failed("Update failed", cause);
    } finally {
      setBusy(null);
    }
  };
  const deleteNow = async (target: Plugin) => {
    setBusy("delete");
    try {
      await client.plugins.delete(target.id);
      plugins.set((current) =>
        (current ?? []).filter((entry) => entry.id !== target.id),
      );
      void refreshWorkspaces();
      showToast({ title: "Plugin deleted", tone: "success" });
      navigation.pop();
    } catch (cause) {
      failed("Deletion failed", cause);
    } finally {
      setBusy(null);
    }
  };
  const remove = () => {
    if (!plugin) return;
    Alert.alert(
      `Delete ${plugin.name}?`,
      "Its skills and MCP servers are removed from every workspace. This cannot be undone.",
      [
        { text: "Cancel", style: "cancel" },
        {
          text: "Delete",
          style: "destructive",
          onPress: () => {
            void deleteNow(plugin);
          },
        },
      ],
    );
  };
  return { plugins, busy, setAvailable, remove };
}

type PluginActions = ReturnType<typeof usePluginActions>;

/** The description and, for admins of shared plugins, the release switch. */
function aboutSections(
  plugin: Plugin,
  releasable: boolean,
  { busy, setAvailable }: PluginActions,
): NativeFormSection[] {
  if (!releasable && !plugin.description) return [];
  const toggle: NativeFormRow = {
    kind: "toggle",
    id: "available",
    testID: "plugin-available",
    label: "Available in this organization",
    subtitle:
      pluginAvailability(plugin) === "Unpublished" ? "Unpublished" : undefined,
    value: plugin.org_enabled,
    disabled: busy === "available" || !canTogglePlugin(plugin),
    onChange: (value: boolean) => void setAvailable(plugin, value),
  };
  return [
    {
      id: "plugin",
      footer: plugin.description || undefined,
      rows: releasable ? [toggle] : [],
    },
  ];
}

/** Skills and MCP servers, or a note that there are none. */
function contentSections(plugin: Plugin): NativeFormSection[] {
  const skills = [...plugin.skills].sort((a, b) => a.position - b.position);
  const servers = plugin.mcp_servers;
  if (!skills.length && !servers.length)
    return [
      {
        id: "contents",
        rows: [
          { kind: "note", id: "empty", text: "No skills or MCP servers yet." },
        ],
      },
    ];
  const sections: NativeFormSection[] = [];
  if (skills.length)
    sections.push({
      id: "skills",
      title: "Skills",
      rows: skills.map((skill) => ({
        kind: "link",
        id: `skill-${skill.id}`,
        title: skill.name,
        subtitle: skill.description || undefined,
        route: route("plugin-skill-view", plugin.id, skill.id),
      })),
    });
  if (servers.length)
    sections.push({
      id: "servers",
      title: "MCP servers",
      rows: servers.map((server) => ({
        kind: "item",
        id: `server-${server.id}`,
        title: server.name,
        subtitle: mcpServerSubtitle(server),
      })),
    });
  return sections;
}

/** Required credentials; a missing one opens a new credential for its service. */
function credentialSections(
  plugin: Plugin,
  push: (route: string) => void,
): NativeFormSection[] {
  const requirements = plugin.credential_requirements;
  if (!requirements.length) return [];
  return [
    {
      id: "credentials",
      title: "Credentials",
      footer: requirements.some((requirement) => !requirement.credential_id)
        ? "Tap a service to add a credential for it."
        : undefined,
      rows: requirements.map((requirement) => ({
        kind: "item",
        id: `requirement-${requirement.id}`,
        title: requirement.service_name,
        subtitle: requirementSubtitle(requirement),
        onPress: requirement.credential_id
          ? undefined
          : () => {
              push(route("credential-new", requirement.service_id));
            },
      })),
    },
  ];
}

function dangerSections(
  plugin: Plugin,
  { busy, remove }: PluginActions,
): NativeFormSection[] {
  if (!plugin.editable) return [];
  return [
    {
      id: "danger",
      rows: [
        {
          kind: "button",
          id: "delete",
          title: "Delete plugin",
          symbol: "trash",
          destructive: true,
          busy: busy === "delete",
          disabled: Boolean(busy),
          onPress: remove,
        },
      ],
    },
  ];
}

/**
 * One plugin: its skills, MCP servers and credentials, its availability in
 * the organization (admins, shared plugins) and editing where allowed.
 */
export function PluginPage({
  pluginId,
}: {
  pluginId: string;
}): React.JSX.Element {
  const { resources, isAdmin } = useSettings();
  const navigation = useSettingsNavigation();
  const plugins = usePlugins();
  const plugin = plugins.data?.find((entry) => entry.id === pluginId);
  const actions = usePluginActions(plugin);

  if (!plugin)
    return (
      <SettingsPage
        title="Plugin"
        sections={[]}
        loading={!plugins.data && !plugins.error}
        empty={
          loadFailure("plugin", plugins) ?? {
            title: "Plugin unavailable",
            description:
              "This plugin no longer exists or isn’t shared with you.",
            symbol: "exclamationmark.triangle",
          }
        }
        testID="settings-plugin"
      />
    );

  // Releasing shared plugins for the organization is an admin setting.
  const releasable = isAdmin && plugin.scope !== "personal";
  const sections: NativeFormSection[] = [
    ...aboutSections(plugin, releasable, actions),
    ...contentSections(plugin),
    ...credentialSections(plugin, navigation.push),
    ...dangerSections(plugin, actions),
  ];

  return (
    <SettingsPage
      title={plugin.name}
      sections={sections}
      primaryAction={
        plugin.editable
          ? {
              title: "Edit",
              onPress: () => {
                openPluginEditor(resources, navigation, plugin);
              },
              disabled: Boolean(actions.busy),
              testID: "edit-plugin",
            }
          : undefined
      }
      testID="settings-plugin"
    />
  );
}
