import React, { useState } from "react";
import type {
  NativeFormRow,
  NativeFormSection,
} from "../../../ui/NativeForm.types";
import { showToast } from "../../../ui/toast";
import { errorMessage } from "../../../state/errors";
import { useSettings, useSettingsNavigation } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import {
  SERVICE_TYPES,
  emptyServiceForm,
  isServiceFormValid,
  serviceCreateInput,
  validateServiceForm,
  type CredentialServiceForm,
  type CredentialServiceType,
} from "./credentialServices";
import { invalidateActiveServices, useOrganizationServices } from "./resources";

type ServiceErrors = ReturnType<typeof validateServiceForm>;
type Edit = (next: Partial<CredentialServiceForm>) => void;

/** One monospace text field and its hint, or the problem with its value. */
function fieldSection(
  hint: string,
  error: string | undefined,
  row: NativeFormRow,
): NativeFormSection {
  return {
    id: "target",
    footer: error ?? hint,
    footerTone: error ? "danger" : "muted",
    rows: [row],
  };
}

type TargetSection = (
  form: CredentialServiceForm,
  errors: ServiceErrors,
  edit: Edit,
) => NativeFormSection;

/** SSH keys have no target to enter: a pair is generated per credential. */
const KEY_PAIR_SECTION: TargetSection = () => ({
  id: "target",
  footer: "An Ed25519 key pair is generated for each credential.",
  rows: [],
});

/** Where a credential of each type goes in the workspace. */
const TARGET_SECTIONS: Partial<Record<CredentialServiceType, TargetSection>> = {
  env: (form, errors, edit) =>
    fieldSection(
      "Injected into workspaces under this name.",
      errors.envVarName,
      {
        kind: "text",
        id: "env-var",
        label: "Environment variable",
        placeholder: "GITHUB_TOKEN",
        monospace: true,
        value: form.envVarName,
        onChange: (envVarName) => {
          edit({ envVarName: envVarName.toUpperCase() });
        },
      },
    ),
  file: (form, errors, edit) =>
    fieldSection("Written to this path in workspaces.", errors.targetPath, {
      kind: "text",
      id: "target-path",
      label: "Target path",
      placeholder: "~/.config/auth.json",
      monospace: true,
      value: form.targetPath,
      onChange: (targetPath) => {
        edit({ targetPath });
      },
    }),
  mcp_oauth: (form, errors, edit) =>
    fieldSection(
      "Fixed HTTPS endpoint without credentials, query, or fragment. OAuth requirements must match this exact endpoint.",
      errors.oauthServerUrl,
      {
        kind: "text",
        id: "oauth-url",
        label: "MCP server URL",
        placeholder: "https://mcp.example.com/mcp",
        keyboard: "url",
        value: form.oauthServerUrl,
        onChange: (oauthServerUrl) => {
          edit({ oauthServerUrl });
        },
      },
    ),
};

function nameSection(
  form: CredentialServiceForm,
  errors: ServiceErrors,
  edit: Edit,
): NativeFormSection {
  return {
    id: "service",
    footer: errors.name,
    footerTone: errors.name ? "danger" : "muted",
    rows: [
      {
        kind: "text",
        id: "name",
        label: "Name",
        placeholder: "GitHub Enterprise",
        value: form.name,
        autoFocus: true,
        onChange: (name) => {
          edit({ name });
        },
      },
      {
        kind: "picker",
        id: "type",
        label: "Type",
        value: form.type,
        groups: [{ options: SERVICE_TYPES }],
        onChange: (type) => {
          edit({ type: type as CredentialServiceType });
        },
      },
    ],
  };
}

function detailsSection(
  form: CredentialServiceForm,
  edit: Edit,
): NativeFormSection {
  return {
    id: "details",
    footer: "Deactivating a service later only stops new credentials.",
    rows: [
      {
        kind: "text",
        id: "label",
        label: "Label (optional)",
        placeholder: "API token",
        value: form.label,
        onChange: (label) => {
          edit({ label });
        },
      },
      {
        kind: "text",
        id: "description",
        label: "Description",
        placeholder: "Used for repository access and API integrations.",
        value: form.description,
        multiline: true,
        prose: true,
        lines: [2, 4],
        onChange: (description) => {
          edit({ description });
        },
      },
    ],
  };
}

/** Creates the service; it starts active and the lists of services reload. */
function useCreateService() {
  const { client, resources } = useSettings();
  const navigation = useSettingsNavigation();
  const services = useOrganizationServices();
  const [busy, setBusy] = useState(false);
  const create = async (form: CredentialServiceForm) => {
    setBusy(true);
    try {
      const created = await client.credentialServices.create(
        serviceCreateInput(form),
      );
      services.set((current) => [...(current ?? []), created]);
      invalidateActiveServices(resources);
      showToast({ title: "Service created", tone: "success" });
      navigation.pop();
    } catch (cause) {
      showToast({
        title: "Failed to create service",
        message: errorMessage(cause, "Please try again."),
        tone: "error",
      });
    } finally {
      setBusy(false);
    }
  };
  return { busy, create };
}

/** Creates an organization-owned credential service; it starts active. */
export function NewCredentialServicePage(): React.JSX.Element {
  const [form, setForm] = useState<CredentialServiceForm>(emptyServiceForm);
  const { busy, create } = useCreateService();
  const errors = validateServiceForm(form);
  const valid = isServiceFormValid(form);
  const edit = (next: Partial<CredentialServiceForm>) => {
    setForm((current) => ({ ...current, ...next }));
  };
  return (
    <SettingsPage
      title="New service"
      sections={[
        nameSection(form, errors, edit),
        (TARGET_SECTIONS[form.type] ?? KEY_PAIR_SECTION)(form, errors, edit),
        detailsSection(form, edit),
      ]}
      primaryAction={{
        title: "Create",
        onPress: () => {
          if (valid) void create(form);
        },
        busy,
        disabled: !valid || busy,
        testID: "create-credential-service",
      }}
      testID="settings-new-credential-service"
    />
  );
}
