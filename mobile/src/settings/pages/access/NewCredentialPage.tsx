import React, { useState } from "react";
import { Linking } from "react-native";
import type { CredentialService } from "@opencuria/chat-core/plugins";
import {
  emptyWebsiteLoginForm,
  websiteLoginComplete,
  websiteLoginInput,
  type WebsiteLoginForm,
} from "@opencuria/chat-core/websiteLogins";
import type { CredentialCreateInput } from "@opencuria/client/types/credentials";
import type {
  NativeFormRow,
  NativeFormSection,
} from "../../../ui/NativeForm.types";
import { loadFailure } from "../../sections";
import {
  useSettings,
  useSettingsNavigation,
  type SettingsChoice,
} from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { BROWSER_HANDOFF_NOTE } from "./CredentialPage";
import { oauthHandoffUrl, serviceUnavailableReason } from "./credentials";
import { serviceTypeLabel } from "./credentialServices";
import { useActiveServices, useCredentials } from "./resources";
import { WEBSITE_LOGIN_NOTE, websiteLoginRows } from "./websiteLoginSections";
import { showFailure, showSuccess } from "../../feedback";

const NO_SERVICES = "No active services. Ask an admin to add or activate one.";

interface CredentialDraft {
  serviceId: string;
  name: string;
  value: string;
  /** User name, secrets and origins of a website login. */
  login: WebsiteLoginForm;
  shared: boolean;
}

function emptyDraft(serviceId: string): CredentialDraft {
  return {
    serviceId,
    name: "",
    value: "",
    login: emptyWebsiteLoginForm(),
    shared: false,
  };
}

/** The value field of a service type: file contents or a secret; none otherwise. */
function valueRows(
  service: CredentialService,
  value: string,
  setValue: (value: string) => void,
): NativeFormRow[] {
  const common = {
    kind: "text",
    id: "value",
    value,
    onChange: setValue,
  } as const;
  switch (service.credential_type) {
    case "file":
      return [
        {
          ...common,
          label: "Contents",
          placeholder: `Contents for ${service.target_path}`,
          multiline: true,
          monospace: true,
          lines: [4, 10],
        },
      ];
    case "env":
      return [
        {
          ...common,
          label: "Value",
          placeholder: `Value for ${service.env_var_name}`,
          secure: true,
        },
      ];
    default:
      return [];
  }
}

function credentialFooter(service: CredentialService): string {
  switch (service.credential_type) {
    case "ssh_key":
      return "An Ed25519 SSH key pair is generated automatically.";
    case "file":
      return `Written to ${service.target_path}. Encrypted and never shown again.`;
    case "website_login":
      return WEBSITE_LOGIN_NOTE;
    default:
      return "Encrypted and never shown again.";
  }
}

/** Name, value and (admins) sharing of a credential for a usable service. */
function credentialSections(
  service: CredentialService,
  draft: CredentialDraft,
  edit: (next: Partial<CredentialDraft>) => void,
  isAdmin: boolean,
): NativeFormSection[] {
  if (service.credential_type === "mcp_oauth")
    return [{ id: "oauth", footer: BROWSER_HANDOFF_NOTE, rows: [] }];
  const credential: NativeFormSection = {
    id: "credential",
    footer: credentialFooter(service),
    rows: [
      {
        kind: "text",
        id: "name",
        label: "Name (optional)",
        placeholder: `${service.name} Credential`,
        value: draft.name,
        onChange: (name) => {
          edit({ name });
        },
      },
      ...(service.credential_type === "website_login"
        ? websiteLoginRows(
            draft.login,
            (login) => {
              edit({ login: { ...draft.login, ...login } });
            },
            false,
          )
        : valueRows(service, draft.value, (value) => {
            edit({ value });
          })),
    ],
  };
  if (!isAdmin) return [credential];
  return [
    credential,
    {
      id: "scope",
      rows: [
        {
          kind: "toggle",
          id: "shared",
          label: "Share with entire organization",
          value: draft.shared,
          onChange: (shared) => {
            edit({ shared });
          },
        },
      ],
    },
  ];
}

/** What a new credential holds: a value, a website login or (SSH) nothing. */
function secretInput(
  service: CredentialService,
  draft: CredentialDraft,
): Pick<CredentialCreateInput, "value" | "website_login"> {
  switch (service.credential_type) {
    case "ssh_key":
      return {};
    case "website_login":
      return { website_login: websiteLoginInput(draft.login, false) };
    default:
      return { value: draft.value };
  }
}

/** Creates the credential, or hands an OAuth service over to the browser. */
function useAddCredential() {
  const { client, isAdmin, serverUrl } = useSettings();
  const navigation = useSettingsNavigation();
  const credentials = useCredentials();
  const [busy, setBusy] = useState(false);
  const add = async (service: CredentialService, draft: CredentialDraft) => {
    if (service.credential_type === "mcp_oauth") {
      await Linking.openURL(
        oauthHandoffUrl(serverUrl, { serviceId: service.id }),
      );
      navigation.pop();
      return;
    }
    setBusy(true);
    try {
      await client.credentials.create({
        service_id: service.id,
        ...(draft.name.trim() ? { name: draft.name.trim() } : {}),
        ...secretInput(service, draft),
        organization_credential: isAdmin && draft.shared,
      });
      await credentials.reload();
      showSuccess("Credential created");
      navigation.pop();
    } catch (cause) {
      showFailure("Creation failed", cause);
    } finally {
      setBusy(false);
    }
  };
  return { busy, add };
}

/** The list of active services to pick from. */
function serviceChoice(
  active: CredentialService[],
  value: string,
  onSelect: (serviceId: string) => void,
): SettingsChoice {
  return {
    title: "Service",
    value,
    emptyText: NO_SERVICES,
    groups: [
      {
        options: active.map((entry) => ({
          value: entry.id,
          label: entry.name,
          subtitle: serviceTypeLabel(entry.credential_type),
        })),
      },
    ],
    onSelect,
  };
}

/** The chosen service; why it cannot be used, in red, or that none is active. */
function serviceSection(
  service: CredentialService | undefined,
  unavailable: string | null,
  anyActive: boolean,
  choose: () => void,
): NativeFormSection {
  return {
    id: "service",
    footer: unavailable ?? (anyActive ? undefined : NO_SERVICES),
    footerTone: unavailable ? "danger" : "muted",
    rows: [
      {
        kind: "value",
        id: "service",
        testID: "credential-service",
        label: "Service",
        value: service?.name ?? "Choose",
        onPress: choose,
      },
    ],
  };
}

/** The chosen service if it can take new credentials, and why not otherwise. */
function chosenService(
  services: CredentialService[] | undefined,
  serviceId: string,
) {
  const service = services?.find((entry) => entry.id === serviceId);
  const unavailable =
    serviceId && services ? serviceUnavailableReason(service) : null;
  return { service, unavailable, usable: unavailable ? undefined : service };
}

function isComplete(
  usable: CredentialService | undefined,
  draft: CredentialDraft,
): boolean {
  if (!usable) return false;
  const type = usable.credential_type;
  if (type === "website_login") return websiteLoginComplete(draft.login);
  return (type !== "env" && type !== "file") || Boolean(draft.value.trim());
}

/** The draft of a new credential and the chosen service it refers to. */
function useCredentialDraft(
  initialServiceId: string | undefined,
  services: CredentialService[] | undefined,
) {
  const [draft, setDraft] = useState<CredentialDraft>(() =>
    emptyDraft(initialServiceId ?? ""),
  );
  const edit = (next: Partial<CredentialDraft>) => {
    setDraft((current) => ({ ...current, ...next }));
  };
  /** Another service starts a new draft. */
  const pick = (serviceId: string) => {
    setDraft(emptyDraft(serviceId));
  };
  const chosen = chosenService(services, draft.serviceId);
  return {
    draft,
    edit,
    pick,
    ...chosen,
    valid: isComplete(chosen.usable, draft),
  };
}

/**
 * Adds a credential for an active service: a value for environment and
 * file credentials, a generated key pair for SSH, user name, secrets and
 * origins for a website login, and a browser handoff for MCP OAuth, whose
 * flow the server binds to a browser session.
 */
export function NewCredentialPage({
  serviceId: initialServiceId,
}: {
  /** A service chosen beforehand, e.g. from a plugin's requirements. */
  serviceId?: string | undefined;
}): React.JSX.Element {
  const { isAdmin } = useSettings();
  const navigation = useSettingsNavigation();
  const services = useActiveServices();
  const { draft, edit, pick, service, unavailable, usable, valid } =
    useCredentialDraft(initialServiceId, services.data);
  const { busy, add } = useAddCredential();
  const active = (services.data ?? []).filter((entry) => entry.is_active);
  const choose = () => {
    navigation.choose(serviceChoice(active, draft.serviceId, pick));
  };
  const sections: NativeFormSection[] = services.data
    ? [
        serviceSection(service, unavailable, active.length > 0, choose),
        ...(usable ? credentialSections(usable, draft, edit, isAdmin) : []),
      ]
    : [];

  return (
    <SettingsPage
      title="New credential"
      sections={sections}
      loading={!services.data && !services.error}
      empty={loadFailure("credential services", services)}
      primaryAction={{
        title: usable?.credential_type === "mcp_oauth" ? "Continue" : "Add",
        onPress: () => {
          if (usable && valid) void add(usable, draft);
        },
        busy,
        disabled: !valid || busy,
        testID: "save-new-credential",
      }}
      testID="settings-new-credential"
    />
  );
}
