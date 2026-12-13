/** Credential requirements of the plugin being edited. */
import React from "react";
import {
  PLACEHOLDER_EXAMPLE,
  emptyRequirementForm,
  removeEntry,
  setRequirementService,
  updateEntry,
  type PluginRequirementForm,
} from "@opencuria/chat-core/pluginForms";
import {
  entryErrors,
  requirementLabel,
} from "@opencuria/chat-core/pluginFormValidation";
import type { CredentialService } from "@opencuria/chat-core/plugins";
import type { Credential } from "@opencuria/client/types/credentials";
import type { NativeFormRow } from "../../../ui/NativeForm.types";
import { route } from "../../routes";
import {
  useSettings,
  useSettingsNavigation,
  type SettingsChoice,
} from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { serviceTypeLabel } from "./credentialServices";
import { usePluginDraft } from "./usePluginDraft";
import {
  EACH_WORKSPACE,
  NO_DRAFT,
  REMOVED,
  findEntry,
  removeSection,
  servicesErrorRows,
  useDraftErrors,
  useUsableCredentials,
} from "./pluginEntryParts";
import { useActiveServices } from "./resources";

function requirementSubtitle(
  requirement: PluginRequirementForm,
  service: CredentialService | undefined,
): string {
  return [
    service?.name,
    requirement.required ? "Required" : "Optional",
    requirement.credentialId ? "Own credential" : "",
  ]
    .filter(Boolean)
    .join(" · ");
}

/** Credentials the plugin needs besides its secret variables. */
export function PluginRequirementsPage({
  draftKey,
}: {
  draftKey: string;
}): React.JSX.Element {
  const navigation = useSettingsNavigation();
  const services = useActiveServices();
  const { draft, update } = usePluginDraft(draftKey);
  const errors = useDraftErrors(draft?.form);
  if (!draft)
    return (
      <SettingsPage title="More credentials" sections={[]} empty={NO_DRAFT} />
    );

  const entryRoute = (uid: string) =>
    route("plugin-requirement", draftKey, uid);
  const links = draft.form.requirements.map(
    (requirement, index): NativeFormRow => {
      const problems = entryErrors(
        errors,
        requirementLabel(requirement, index),
      );
      const service = services.data?.find(
        (entry) => entry.id === requirement.serviceId,
      );
      return {
        kind: "link",
        id: `requirement-${requirement.uid}`,
        title: requirement.reqKey.trim() || `Requirement #${String(index + 1)}`,
        subtitle: problems[0] ?? requirementSubtitle(requirement, service),
        subtitleTone: problems.length ? "danger" : "muted",
        route: entryRoute(requirement.uid),
      };
    },
  );
  const add = () => {
    const requirement = emptyRequirementForm();
    update((form) => ({
      ...form,
      requirements: [...form.requirements, requirement],
    }));
    navigation.push(entryRoute(requirement.uid));
  };
  return (
    <SettingsPage
      title="More credentials"
      sections={[
        {
          id: "requirements",
          footer: `Credentials besides secret variables, such as an OAuth sign-in. Use them in values as ${PLACEHOLDER_EXAMPLE}.`,
          rows: [
            ...links,
            ...servicesErrorRows(services),
            {
              kind: "button",
              id: "add-requirement",
              title: "Add credential",
              symbol: "plus",
              onPress: add,
            },
          ],
        },
      ]}
      testID="settings-plugin-requirements"
    />
  );
}

/** Services a requirement may use: global ones and the organization's own. */
function serviceChoice(
  requirement: PluginRequirementForm,
  available: CredentialService[],
  problem: string | null,
  onSelect: (service: CredentialService) => void,
): SettingsChoice {
  return {
    title: "Credential service",
    value: requirement.serviceId,
    emptyText: problem ?? "No credential services are available.",
    groups: [
      {
        options: available.map((entry) => ({
          value: entry.id,
          label: entry.name,
          subtitle: `${serviceTypeLabel(entry.credential_type)}${entry.is_active ? "" : " (inactive)"}`,
        })),
      },
    ],
    onSelect: (id) => {
      const chosen = available.find((entry) => entry.id === id);
      if (chosen) onSelect(chosen);
    },
  };
}

/** Each workspace adds its own credential, or the plugin always uses one. */
function credentialChoice(
  requirement: PluginRequirementForm,
  ofService: Credential[],
  onSelect: (credentialId: string) => void,
): SettingsChoice {
  return {
    title: "Credential",
    value: requirement.credentialId || EACH_WORKSPACE,
    groups: [
      {
        options: [
          { value: EACH_WORKSPACE, label: "Each workspace adds its own" },
        ],
      },
      ...(ofService.length
        ? [
            {
              title: "Always use",
              options: ofService.map((credential) => ({
                value: credential.id,
                label: credential.name,
              })),
            },
          ]
        : []),
    ],
    onSelect: (value) => {
      onSelect(value === EACH_WORKSPACE ? "" : value);
    },
  };
}

/** Key, description and whether the requirement is required. */
function detailRows(
  requirement: PluginRequirementForm,
  edit: (next: Partial<PluginRequirementForm>) => void,
): NativeFormRow[] {
  return [
    {
      kind: "text",
      id: "requirement-key",
      label: "Key",
      monospace: true,
      value: requirement.reqKey,
      onChange: (reqKey) => {
        edit({ reqKey });
      },
    },
    {
      kind: "text",
      id: "requirement-description",
      label: "Description",
      prose: true,
      value: requirement.description,
      onChange: (description) => {
        edit({ description });
      },
    },
    {
      kind: "toggle",
      id: "requirement-required",
      label: "Required",
      value: requirement.required,
      onChange: (required) => {
        edit({ required });
      },
    },
  ];
}

/** The service and credential rows, each opening its picker. */
function sourceRows(
  requirement: PluginRequirementForm,
  available: CredentialService[],
  usable: Credential[],
  pick: {
    choose: (choice: SettingsChoice) => void;
    problem: string | null;
    setService: (service: CredentialService) => void;
    edit: (next: Partial<PluginRequirementForm>) => void;
  },
): NativeFormRow[] {
  const service = available.find((entry) => entry.id === requirement.serviceId);
  const ofService = usable.filter(
    (credential) => credential.service_id === requirement.serviceId,
  );
  const linked = ofService.find(
    (credential) => credential.id === requirement.credentialId,
  );
  return [
    {
      kind: "value",
      id: "requirement-service",
      label: "Credential service",
      value: service?.name ?? "Choose",
      onPress: () => {
        pick.choose(
          serviceChoice(requirement, available, pick.problem, pick.setService),
        );
      },
    },
    {
      kind: "value",
      id: "requirement-credential",
      label: "Credential",
      value: requirement.credentialId
        ? (linked?.name ?? "Chosen credential")
        : "Each workspace adds its own",
      onPress: requirement.serviceId
        ? () => {
            pick.choose(
              credentialChoice(requirement, ofService, (credentialId) => {
                pick.edit({ credentialId });
              }),
            );
          }
        : undefined,
    },
  ];
}

/** One credential requirement of a plugin draft and its service. */
export function PluginRequirementPage({
  draftKey,
  uid,
}: {
  draftKey: string;
  uid: string;
}): React.JSX.Element {
  const { organizationId } = useSettings();
  const navigation = useSettingsNavigation();
  const services = useActiveServices();
  const { draft, update } = usePluginDraft(draftKey);
  const usable = useUsableCredentials(draft?.form.scope);
  const errors = useDraftErrors(draft?.form);
  const found = findEntry(draft?.form.requirements, uid);
  if (!found)
    return <SettingsPage title="Requirement" sections={[]} empty={REMOVED} />;

  const { entry: requirement, index } = found;
  const available = (services.data ?? []).filter(
    (service) =>
      !service.organization_id || service.organization_id === organizationId,
  );
  const problems = entryErrors(errors, requirementLabel(requirement, index));
  const edit = (next: Partial<PluginRequirementForm>) => {
    update((form) =>
      updateEntry(form, "requirements", uid, (entry) => ({
        ...entry,
        ...next,
      })),
    );
  };
  const placeholder = `{{credential.${requirement.reqKey.trim() || "KEY"}}}`;
  const rows: NativeFormRow[] = [
    ...sourceRows(requirement, available, usable, {
      choose: navigation.choose,
      problem: services.error,
      setService: (chosen) => {
        update((form) => setRequirementService(form, uid, chosen));
      },
      edit,
    }),
    ...detailRows(requirement, edit),
  ];
  return (
    <SettingsPage
      title={requirement.reqKey.trim() || "Requirement"}
      sections={[
        {
          id: "service",
          footer: problems.join(" ") || `Use it in values as ${placeholder}.`,
          footerTone: problems.length ? "danger" : "muted",
          rows,
        },
        removeSection("Remove requirement", () => {
          navigation.pop();
          update((form) => removeEntry(form, "requirements", uid));
        }),
      ]}
      testID="settings-plugin-requirement"
    />
  );
}
