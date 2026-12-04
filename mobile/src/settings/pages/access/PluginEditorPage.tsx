import React, { useState } from "react";
import {
  emptyMcpForm,
  emptySkillForm,
  type PluginFormModel,
  keepUsableCredentials,
} from "@opencuria/chat-core/pluginForms";
import {
  formToCreateIn,
  formToUpdateIn,
} from "@opencuria/chat-core/pluginFormPayloads";
import {
  entryErrors,
  generalErrors,
  mcpLabel,
  requirementLabel,
  skillLabel,
  validatePluginForm,
} from "@opencuria/chat-core/pluginFormValidation";
import type { Credential } from "@opencuria/client/types/credentials";
import type {
  NativeFormRow,
  NativeFormSection,
} from "../../../ui/NativeForm.types";
import { showToast } from "../../../ui/toast";
import { errorMessage } from "../../../state/errors";
import { route } from "../../routes";
import { useSettings, useSettingsNavigation } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { mcpFormSubtitle } from "./plugins";
import type { PluginDraft } from "./pluginDraft";
import { NO_DRAFT, servicesErrorRows } from "./pluginEntryParts";
import { CREDENTIALS, useActiveServices, usePlugins } from "./resources";
import { usePluginDraft } from "./usePluginDraft";

type DraftUpdate = (change: (form: PluginFormModel) => PluginFormModel) => void;

/** Saves a new or edited plugin; the composer then reloads skills. */
function useSavePlugin() {
  const { client, refreshWorkspaces } = useSettings();
  const navigation = useSettingsNavigation();
  const plugins = usePlugins();
  const [busy, setBusy] = useState(false);
  const store = async ({ pluginId, form }: PluginDraft) => {
    if (pluginId) {
      const saved = await client.plugins.update(pluginId, formToUpdateIn(form));
      plugins.set((current) =>
        (current ?? []).map((plugin) =>
          plugin.id === saved.id ? saved : plugin,
        ),
      );
      showToast({ title: "Plugin saved", tone: "success" });
      navigation.pop();
      return;
    }
    const created = await client.plugins.create(formToCreateIn(form));
    plugins.set((current) => [...(current ?? []), created]);
    showToast({ title: "Plugin created", tone: "success" });
    navigation.replace(route("plugin", created.id));
  };
  const save = async (draft: PluginDraft) => {
    setBusy(true);
    try {
      await store(draft);
      // The composer offers the skills of usable plugins.
      void refreshWorkspaces();
    } catch (cause) {
      showToast({
        title: draft.pluginId ? "Saving failed" : "Creation failed",
        message: errorMessage(cause, "Please try again."),
        tone: "error",
      });
    } finally {
      setBusy(false);
    }
  };
  return { busy, save };
}

function generalSection(
  { form, pluginId }: PluginDraft,
  problem: string | undefined,
  update: DraftUpdate,
): NativeFormSection {
  return {
    id: "plugin",
    footer: problem,
    footerTone: "danger",
    rows: [
      {
        kind: "text",
        id: "name",
        label: "Name",
        value: form.name,
        autoFocus: !pluginId,
        onChange: (name) => {
          update((current) => ({ ...current, name }));
        },
      },
      {
        kind: "text",
        id: "description",
        label: "Description",
        value: form.description,
        multiline: true,
        prose: true,
        lines: [2, 5],
        onChange: (description) => {
          update((current) => ({ ...current, description }));
        },
      },
    ],
  };
}

/**
 * Who can use a new plugin (admins). Organization plugins share
 * organization credentials only, so other credential choices are dropped.
 */
function scopeSection(
  form: PluginFormModel,
  update: DraftUpdate,
  isOrganizationCredential: (id: string) => boolean,
): NativeFormSection {
  return {
    id: "scope",
    footer:
      form.scope === "organization"
        ? "Members can use it once you make it available."
        : undefined,
    rows: [
      {
        kind: "picker",
        id: "scope",
        label: "Available to",
        value: form.scope,
        groups: [
          {
            options: [
              { value: "personal", label: "Only me" },
              { value: "organization", label: "Everyone in the organization" },
            ],
          },
        ],
        onChange: (scope: string) => {
          update((current) =>
            keepUsableCredentials(
              { ...current, scope: scope as PluginFormModel["scope"] },
              (id) => scope !== "organization" || isOrganizationCredential(id),
            ),
          );
        },
      },
    ],
  };
}

/** How the entry links of the editor open and add entries. */
interface EntryLinks {
  errors: string[];
  open: (page: string, uid: string) => string;
  push: (route: string) => void;
  update: DraftUpdate;
}

function entryTone(problems: string[]) {
  return problems.length ? ("danger" as const) : ("muted" as const);
}

function skillsSection(
  form: PluginFormModel,
  { errors, open, push, update }: EntryLinks,
): NativeFormSection {
  return {
    id: "skills",
    title: "Skills",
    rows: [
      ...form.skills.map((skill, index): NativeFormRow => {
        const problems = entryErrors(errors, skillLabel(index));
        return {
          kind: "link",
          id: `skill-${skill.uid}`,
          title: skill.name.trim() || skillLabel(index),
          subtitle: problems[0] ?? (skill.description.trim() || undefined),
          subtitleTone: entryTone(problems),
          route: open("plugin-skill", skill.uid),
        };
      }),
      {
        kind: "button",
        id: "add-skill",
        title: "Add skill",
        symbol: "plus",
        onPress: () => {
          const skill = emptySkillForm();
          update((current) => ({
            ...current,
            skills: [...current.skills, skill],
          }));
          push(open("plugin-skill", skill.uid));
        },
      },
    ],
  };
}

function serversSection(
  form: PluginFormModel,
  { errors, open, push, update }: EntryLinks,
  importRoute: string,
): NativeFormSection {
  return {
    id: "servers",
    title: "MCP servers",
    rows: [
      ...form.mcps.map((mcp, index): NativeFormRow => {
        const problems = entryErrors(errors, mcpLabel(mcp, index));
        return {
          kind: "link",
          id: `server-${mcp.uid}`,
          title: mcp.name.trim() || `MCP server #${String(index + 1)}`,
          subtitle: problems[0] ?? (mcpFormSubtitle(mcp) || undefined),
          subtitleTone: entryTone(problems),
          route: open("plugin-mcp", mcp.uid),
        };
      }),
      {
        kind: "button",
        id: "add-server",
        title: "Add MCP server",
        symbol: "plus",
        onPress: () => {
          const mcp = emptyMcpForm();
          update((current) => ({ ...current, mcps: [...current.mcps, mcp] }));
          push(open("plugin-mcp", mcp.uid));
        },
      },
      {
        kind: "button",
        id: "paste-servers",
        title: "Paste configuration",
        symbol: "doc.on.clipboard",
        onPress: () => {
          push(importRoute);
        },
      },
    ],
  };
}

function advancedSection(
  form: PluginFormModel,
  errors: string[],
  requirementsRoute: string,
  services: Parameters<typeof servicesErrorRows>[0],
): NativeFormSection {
  const problems = form.requirements.flatMap((requirement, index) =>
    entryErrors(errors, requirementLabel(requirement, index)),
  );
  return {
    id: "advanced",
    title: "Advanced",
    rows: [
      {
        kind: "link",
        id: "requirements",
        title: "More credentials",
        subtitle: problems[0],
        subtitleTone: "danger",
        value: form.requirements.length
          ? String(form.requirements.length)
          : undefined,
        route: requirementsRoute,
      },
      ...servicesErrorRows(services),
    ],
  };
}

/**
 * Creates or edits a plugin: name, description and who can use it, then one
 * page per skill and MCP server. Credential requirements sit under
 * Advanced. The draft is validated as in the webapp before it can be saved.
 */
export function PluginEditorPage({
  draftKey,
}: {
  draftKey: string;
}): React.JSX.Element {
  const { resources, isAdmin } = useSettings();
  const navigation = useSettingsNavigation();
  const { draft, update } = usePluginDraft(draftKey);
  const services = useActiveServices();
  const { busy, save } = useSavePlugin();

  if (!draft)
    return <SettingsPage title="Plugin" sections={[]} empty={NO_DRAFT} />;

  const { form, pluginId } = draft;
  const errors = validatePluginForm({
    ...form,
    availableServices: services.data ?? [],
  });
  const links: EntryLinks = {
    errors,
    open: (page, uid) => route(page, draftKey, uid),
    push: navigation.push,
    update,
  };
  // Choices were made from the credentials loaded by the server pages.
  const isOrganizationCredential = (id: string) =>
    (resources.get<Credential[]>(CREDENTIALS).data ?? []).some(
      (credential) =>
        credential.id === id && credential.scope === "organization",
    );
  const sections: NativeFormSection[] = [
    generalSection(draft, generalErrors(errors)[0], update),
    // Organization plugins need an admin; the scope is chosen once.
    ...(!pluginId && isAdmin
      ? [scopeSection(form, update, isOrganizationCredential)]
      : []),
    skillsSection(form, links),
    serversSection(form, links, route("plugin-mcp-import", draftKey)),
    advancedSection(
      form,
      errors,
      route("plugin-requirements", draftKey),
      services,
    ),
  ];

  return (
    <SettingsPage
      title={pluginId ? "Edit plugin" : "New plugin"}
      sections={sections}
      primaryAction={{
        title: pluginId ? "Save" : "Create",
        onPress: () => void save(draft),
        busy,
        disabled: busy || errors.length > 0 || !services.data,
        testID: "save-plugin",
      }}
      testID="settings-plugin-editor"
    />
  );
}
