import React, { useState } from "react";
import type { CorePlugin } from "@opencuria/chat-core/plugins";
import type { OrganizationDetail } from "@opencuria/client/types/account";
import { formatMinutesAsDuration } from "@opencuria/chat-core/workspaceLifecycle";
import type {
  NativeFormRow,
  NativeFormSection,
} from "../../ui/NativeForm.types";
import { showFailure } from "../feedback";
import { useResource } from "../resources";
import { useSettings } from "../SettingsContext";
import { SettingsPage } from "../SettingsPage";
import { autosaveSection, loadFailure } from "../sections";
import { useAutosave } from "../useAutosave";

const MAX_TIMEOUT_MINUTES = 10080;
const DEFAULT_TIMEOUT_MINUTES = 240;
const PRESETS = [30, 60, 120, 240, 480, 720, 1440, 4320, 10080];
const CUSTOM = "custom";

interface PolicyForm {
  stopInactive: boolean;
  /** Text while editing a custom value; validated before saving. */
  minutes: string;
  versions: number;
}

function toForm(organization: OrganizationDetail): PolicyForm {
  const minutes = organization.workspace_auto_stop_timeout_minutes;
  return {
    stopInactive: minutes != null,
    minutes: String(minutes ?? DEFAULT_TIMEOUT_MINUTES),
    versions: organization.image_versions_to_keep,
  };
}

/** A whole number of minutes from 1 to 7 days, or `null` when invalid. */
function parseTimeoutMinutes(text: string): number | null {
  if (!/^\d+$/.test(text.trim())) return null;
  const value = Number(text.trim());
  return value >= 1 && value <= MAX_TIMEOUT_MINUTES ? value : null;
}

function isValidPolicy(form: PolicyForm | null): boolean {
  if (!form) return false;
  if (form.stopInactive && parseTimeoutMinutes(form.minutes) === null)
    return false;
  return form.versions >= 1 && form.versions <= 20;
}

/** How the page edits the form. */
interface PolicyEditing {
  form: PolicyForm;
  custom: boolean;
  setCustom: (custom: boolean) => void;
  edit: (next: Partial<PolicyForm>) => void;
}

/** "Stop after" with the presets and Custom, then the custom minutes. */
function timeoutRows({
  form,
  custom,
  setCustom,
  edit,
}: PolicyEditing): NativeFormRow[] {
  if (!form.stopInactive) return [];
  const picker: NativeFormRow = {
    kind: "picker",
    id: "timeout",
    label: "Stop after",
    value: custom ? CUSTOM : form.minutes,
    groups: [
      {
        options: [
          ...PRESETS.map((value) => ({
            value: String(value),
            label: formatMinutesAsDuration(value),
          })),
          { value: CUSTOM, label: "Custom" },
        ],
      },
    ],
    onChange: (value) => {
      setCustom(value === CUSTOM);
      if (value !== CUSTOM) edit({ minutes: value });
    },
  };
  if (!custom) return [picker];
  return [
    picker,
    {
      kind: "text",
      id: "timeout-minutes",
      label: "Minutes",
      placeholder: "Minutes (1–10080)",
      keyboard: "number",
      value: form.minutes,
      onChange: (value: string) => {
        edit({ minutes: value });
      },
    },
  ];
}

function stopSubtitle(form: PolicyForm, minutes: number | null) {
  if (!form.stopInactive)
    return "Inactive workspaces keep running until someone stops them.";
  return minutes !== null
    ? `Inactive workspaces stop after ${formatMinutesAsDuration(minutes)}.`
    : undefined;
}

function autoStopSection(
  editing: PolicyEditing,
  name: string | undefined,
): NativeFormSection {
  const { form, edit } = editing;
  const minutes = parseTimeoutMinutes(form.minutes);
  const invalid = form.stopInactive && minutes === null;
  return {
    id: "auto-stop",
    title: "Inactive workspaces",
    footer: invalid
      ? "Enter a whole number of minutes between 1 and 10080."
      : `Applies to all workspaces${name ? ` in ${name}` : ""}. Inactivity means no prompts, terminal input, or file interactions. Active prompt sessions prevent auto-stop until they finish.`,
    footerTone: invalid ? "danger" : "muted",
    rows: [
      {
        kind: "toggle",
        id: "stop-inactive",
        label: "Stop inactive workspaces",
        subtitle: stopSubtitle(form, minutes),
        value: form.stopInactive,
        onChange: (value) => {
          edit({ stopInactive: value });
        },
      },
      ...timeoutRows(editing),
    ],
  };
}

function imagesSection({ form, edit }: PolicyEditing): NativeFormSection {
  return {
    id: "images",
    title: "Images",
    footer:
      "Older versions are deleted automatically once no workspace uses them.",
    rows: [
      {
        kind: "stepper",
        id: "versions",
        label: "Versions to keep",
        value: form.versions,
        min: 1,
        max: 20,
        step: 1,
        format: (value) => String(value),
        onChange: (value) => {
          edit({ versions: value });
        },
      },
    ],
  };
}

/**
 * The form of a loaded policy: the server's values until the first edit, and
 * whether the timeout is a custom value (at first: not one of the presets).
 */
function usePolicyForm(data: OrganizationDetail | undefined) {
  const [edited, setEdited] = useState<PolicyForm | null>(null);
  const [customChoice, setCustom] = useState<boolean | null>(null);
  const form = edited ?? (data ? toForm(data) : null);
  const custom =
    customChoice ?? (form ? !PRESETS.includes(Number(form.minutes)) : false);
  const edit = (next: Partial<PolicyForm>) => {
    setEdited((current) => {
      const base = current ?? (data ? toForm(data) : null);
      return base ? { ...base, ...next } : null;
    });
  };
  return { form, custom, setCustom, edit };
}

/**
 * Core capabilities (Computer Use, Apps): on in every workspace; the
 * organization may switch one off.
 */
function useCoreCapabilities(organizationId: string) {
  const { client, resources } = useSettings();
  const core = useResource(resources, `core-plugins:${organizationId}`, () =>
    client.plugins.listCore(),
  );
  const [busy, setBusy] = useState<string | null>(null);
  const toggle = async (capability: CorePlugin, enabled: boolean) => {
    setBusy(capability.id);
    try {
      const saved = await client.plugins.setCore(capability.id, enabled);
      core.set((current) =>
        (current ?? []).map((item) => (item.id === saved.id ? saved : item)),
      );
    } catch (cause) {
      showFailure(`Failed to update ${capability.name}`, cause);
    } finally {
      setBusy(null);
    }
  };
  return { core, busy, toggle };
}

function coreSection({
  core,
  busy,
  toggle,
}: ReturnType<typeof useCoreCapabilities>): NativeFormSection[] {
  if (!core.data?.length) return [];
  return [
    {
      id: "core",
      title: "Core capabilities",
      footer:
        "On in every workspace without setup. Switch one off to keep agents in this organization from using it.",
      rows: core.data.map((capability) => ({
        kind: "toggle" as const,
        id: `core-${capability.id}`,
        testID: `core-${capability.id}`,
        label: capability.name,
        subtitle: capability.description,
        value: capability.enabled,
        disabled: busy === capability.id,
        onChange: (value: boolean) => void toggle(capability, value),
      })),
    },
  ];
}

const POLICY_PAGE = {
  title: "Workspace policy",
  testID: "settings-policy",
} as const;

function PolicyEditor({
  organizationId,
}: {
  organizationId: string;
}): React.JSX.Element {
  const { client, organization, resources } = useSettings();
  const policy = useResource(resources, `organization:${organizationId}`, () =>
    client.organizations.get(organizationId),
  );
  const { form, custom, setCustom, edit } = usePolicyForm(policy.data);
  const capabilities = useCoreCapabilities(organizationId);
  const autosave = useAutosave(
    form,
    async (value) => {
      const saved = await client.organizations.updateWorkspacePolicy(
        organizationId,
        {
          workspace_auto_stop_timeout_minutes: value.stopInactive
            ? parseTimeoutMinutes(value.minutes)
            : null,
          image_versions_to_keep: value.versions,
        },
      );
      policy.set(saved);
    },
    {
      valid: isValidPolicy(form),
      failure: "Failed to update workspace policy",
    },
  );
  const name = policy.data?.name ?? organization?.name;
  const failure = form ? undefined : loadFailure("workspace policy", policy);
  const sections: NativeFormSection[] = form
    ? [
        autoStopSection({ form, custom, setCustom, edit }, name),
        imagesSection({ form, custom, setCustom, edit }),
        autosaveSection(autosave),
        ...coreSection(capabilities),
      ]
    : [];
  return (
    <SettingsPage
      {...POLICY_PAGE}
      sections={failure ? [] : sections}
      empty={failure}
      loading={!form && !policy.error}
    />
  );
}

/**
 * Organization-wide workspace policy ("General" in the webapp): auto-stop
 * after inactivity, how many image versions to keep and the core
 * capabilities. Admin-only (members never reach it); changes save
 * automatically.
 */
export function WorkspacePolicyPage(): React.JSX.Element {
  const { organizationId } = useSettings();
  return organizationId ? (
    <PolicyEditor organizationId={organizationId} />
  ) : (
    <SettingsPage {...POLICY_PAGE} sections={[]} loading />
  );
}
