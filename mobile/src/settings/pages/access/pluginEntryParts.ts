/** Hooks and sections the plugin entry pages share. */
import type { PluginFormModel } from "@opencuria/chat-core/pluginForms";
import { validatePluginForm } from "@opencuria/chat-core/pluginFormValidation";
import type { Credential } from "@opencuria/client/types/credentials";
import type {
  NativeFormEmptyState,
  NativeFormRow,
  NativeFormSection,
} from "../../../ui/NativeForm.types";
import { errorRows } from "../../../ui/formStates";
import { useActiveServices, useCredentials } from "./resources";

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

/** Credentials a plugin may use: organization plugins share organization ones only. */
export function useUsableCredentials(
  scope: PluginFormModel["scope"] | undefined,
): Credential[] {
  const credentials = useCredentials();
  return (credentials.data ?? []).filter(
    (credential) =>
      scope !== "organization" || credential.scope === "organization",
  );
}

/** An entry of a draft list and its position; `undefined` once removed. */
export function findEntry<T extends { uid: string }>(
  entries: T[] | undefined,
  uid: string,
): { entry: T; index: number } | undefined {
  const index = entries ? entries.findIndex((entry) => entry.uid === uid) : -1;
  const entry = entries?.[index];
  return entry ? { entry, index } : undefined;
}

/** Why the credential services could not load, with Retry; none otherwise. */
export function servicesErrorRows(services: {
  error: string | null;
  loading: boolean;
  reload: () => Promise<void>;
}): NativeFormRow[] {
  return services.error
    ? errorRows(
        "services",
        `Couldn’t load credential services: ${services.error}`,
        () => void services.reload(),
        services.loading,
      )
    : [];
}

export const EACH_WORKSPACE = ":each-workspace";
export const ENTER_VALUE = ":value";

/** Validation of the whole draft, for the errors of one entry. */
export function useDraftErrors(form: PluginFormModel | undefined): string[] {
  const services = useActiveServices();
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
