/** Hooks and sections the plugin entry pages share. */
import { type PluginFormModel } from "@opencuria/chat-core/pluginForms";
import { validatePluginForm } from "@opencuria/chat-core/pluginFormValidation";
import type { Credential } from "@opencuria/client/types/credentials";
import type {
  NativeFormEmptyState,
  NativeFormSection,
} from "../../../ui/NativeForm.types";
import { useResource } from "../../resources";
import { useSettings } from "../../SettingsContext";
import { ACTIVE_SERVICES, CREDENTIALS, loadServices } from "./resources";

export const REMOVED: NativeFormEmptyState = {
  title: "Removed",
  description: "This entry is no longer part of the plugin.",
  symbol: "trash",
};

export const NO_DRAFT: NativeFormEmptyState = {
  title: "Draft unavailable",
  description: "Open the plugin again to edit it.",
  symbol: "exclamationmark.triangle",
};

/** Credential services, shared with the editor. */
export function useServices() {
  const { client, resources } = useSettings();
  return useResource(resources, ACTIVE_SERVICES, () => loadServices(client));
}

/** Credentials a plugin may use: organization plugins share organization ones only. */
export function useUsableCredentials(
  scope: PluginFormModel["scope"] | undefined,
): Credential[] {
  const { client, resources } = useSettings();
  const credentials = useResource(resources, CREDENTIALS, () =>
    client.credentials.list(),
  );
  return (credentials.data ?? []).filter(
    (credential) =>
      scope !== "organization" || credential.scope === "organization",
  );
}

export const EACH_WORKSPACE = ":each-workspace";
export const ENTER_VALUE = ":value";

/** Validation of the whole draft, for the errors of one entry. */
export function useDraftErrors(form: PluginFormModel | undefined): string[] {
  const services = useServices();
  return form
    ? validatePluginForm({ ...form, availableServices: services.data ?? [] })
    : [];
}

/** A "Remove …" button that drops the entry and goes back. */
export function removeSection(
  title: string,
  onPress: () => void,
): NativeFormSection {
  return {
    id: "remove",
    rows: [
      {
        kind: "button",
        id: "remove",
        title,
        symbol: "trash",
        destructive: true,
        onPress,
      },
    ],
  };
}
