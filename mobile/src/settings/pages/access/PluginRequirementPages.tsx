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
import type { NativeFormRow } from "../../../ui/NativeForm.types";
import { errorRows } from "../../../ui/formStates";
import { route } from "../../routes";
import { useSettings, useSettingsNavigation } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { serviceTypeLabel } from "./credentialServices";
import { usePluginDraft } from "./usePluginDraft";
import {
  EACH_WORKSPACE,
  NO_DRAFT,
  REMOVED,
  removeSection,
  useDraftErrors,
  useUsableCredentials,
} from "./pluginEntryParts";
import { useActiveServices } from "./resources";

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
  return (
    <SettingsPage
      title="More credentials"
      sections={[
        {
          id: "requirements",
          footer: `Credentials besides secret variables, such as an OAuth sign-in. Use them in values as ${PLACEHOLDER_EXAMPLE}.`,
          rows: [
            ...draft.form.requirements.map((requirement, index) => {
              const problems = entryErrors(
                errors,
                requirementLabel(requirement, index),
              );
              const service = services.data?.find(
                (entry) => entry.id === requirement.serviceId,
              );
              return {
                kind: "link" as const,
                id: `requirement-${requirement.uid}`,
                title:
                  requirement.reqKey.trim() ||
                  `Requirement #${String(index + 1)}`,
                subtitle:
                  problems[0] ??
                  [
                    service?.name,
                    requirement.required ? "Required" : "Optional",
                    requirement.credentialId ? "Own credential" : "",
                  ]
                    .filter(Boolean)
                    .join(" · "),
                subtitleTone: problems.length
                  ? ("danger" as const)
                  : ("muted" as const),
                route: entryRoute(requirement.uid),
              };
            }),
            ...(services.error
              ? errorRows(
                  "services",
                  `Couldn’t load credential services: ${services.error}`,
                  () => void services.reload(),
                  services.loading,
                )
              : []),
            {
              kind: "button",
              id: "add-requirement",
              title: "Add credential",
              symbol: "plus",
              onPress: () => {
                const requirement = emptyRequirementForm();
                update((form) => ({
                  ...form,
                  requirements: [...form.requirements, requirement],
                }));
                navigation.push(entryRoute(requirement.uid));
              },
            },
          ],
        },
      ]}
      testID="settings-plugin-requirements"
    />
  );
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
  const index =
    draft?.form.requirements.findIndex((entry) => entry.uid === uid) ?? -1;
  const requirement = index >= 0 ? draft!.form.requirements[index] : undefined;
  if (!requirement)
    return <SettingsPage title="Requirement" sections={[]} empty={REMOVED} />;

  const available = (services.data ?? []).filter(
    (service) =>
      !service.organization_id || service.organization_id === organizationId,
  );
  const service = available.find((entry) => entry.id === requirement.serviceId);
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
  const ofService = usable.filter(
    (credential) => credential.service_id === requirement.serviceId,
  );
  const linked = ofService.find(
    (credential) => credential.id === requirement.credentialId,
  );

  const rows: NativeFormRow[] = [
    {
      kind: "value",
      id: "requirement-service",
      label: "Credential service",
      value: service?.name ?? "Choose",
      onPress: () => {
        navigation.choose({
          title: "Credential service",
          value: requirement.serviceId,
          emptyText: services.error ?? "No credential services are available.",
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
            if (chosen)
              update((form) => setRequirementService(form, uid, chosen));
          },
        });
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
            navigation.choose({
              title: "Credential",
              value: requirement.credentialId || EACH_WORKSPACE,
              groups: [
                {
                  options: [
                    {
                      value: EACH_WORKSPACE,
                      label: "Each workspace adds its own",
                    },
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
                edit({
                  credentialId: value === EACH_WORKSPACE ? "" : value,
                });
              },
            });
          }
        : undefined,
    },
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
