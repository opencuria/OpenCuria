import React, { useState } from "react";
import type {
  ProviderAccount,
  ProviderAccountInfo,
} from "@opencuria/chat-core/providerAccounts";
import type {
  NativeFormRow,
  NativeFormSection,
} from "../../../ui/NativeForm.types";
import { showToast } from "../../../ui/toast";
import { errorMessage } from "../../../state/errors";
import { route } from "../../routes";
import { loadFailure, refreshError } from "../../sections";
import { useSettings, useSettingsNavigation } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { useProviderAccounts } from "./resources";

/** Makes an account (or none) the one new responses use. */
function useSelectAccount(provider: ProviderAccountInfo) {
  const { client, onCatalogChanged } = useSettings();
  const accounts = useProviderAccounts();
  const [busy, setBusy] = useState<string | null>(null);
  const select = async (accountId: string | null) => {
    setBusy(accountId ?? "none");
    try {
      await client.providerAccounts.select(provider.id, accountId);
      await accounts.reload();
      onCatalogChanged();
    } catch (cause) {
      showToast({
        title: "Failed to change active account",
        message: errorMessage(cause, "Please try again."),
        tone: "error",
      });
    } finally {
      setBusy(null);
    }
  };
  return { busy, select };
}

function accountRow(
  account: ProviderAccount,
  view: {
    busy: string | null;
    select: (accountId: string) => void;
    edit: (account: ProviderAccount) => void;
  },
): NativeFormRow {
  return {
    kind: "item",
    id: `account-${account.id}`,
    testID: `account-${account.id}`,
    title: account.label,
    subtitle: [
      account.scope === "organization" ? "Organization shared" : "Personal",
      account.connected ? "" : "Not connected",
    ]
      .filter(Boolean)
      .join(" · "),
    subtitleTone: account.connected ? "muted" : "warning",
    selected: account.is_active,
    busy: view.busy === account.id,
    disabled: Boolean(view.busy),
    onPress:
      account.connected && !account.is_active
        ? () => {
            view.select(account.id);
          }
        : undefined,
    onInfo: account.can_manage
      ? () => {
          view.edit(account);
        }
      : undefined,
    infoLabel: `Edit ${account.label}`,
  };
}

/**
 * The accounts of one provider: tap a connected account to use it for new
 * responses, edit your own (admins also shared ones), or add another.
 */
export function ProviderAccountsPage({
  provider,
}: {
  provider: ProviderAccountInfo;
}): React.JSX.Element {
  const navigation = useSettingsNavigation();
  const accounts = useProviderAccounts();
  const { busy, select } = useSelectAccount(provider);
  const own = (accounts.data ?? []).filter(
    (account) => account.provider === provider.id,
  );
  const view = {
    busy,
    select: (accountId: string) => void select(accountId),
    edit: (account: ProviderAccount) => {
      navigation.push(route("provider-account", provider.id, account.id));
    },
  };
  const sections: NativeFormSection[] = own.length
    ? [
        {
          id: "accounts",
          footer: "New responses use the selected account.",
          rows: own.map((account) => accountRow(account, view)),
        },
        {
          id: "none",
          rows: [
            {
              kind: "button",
              id: "use-none",
              title: "Use no account",
              disabled:
                Boolean(busy) || !own.some((account) => account.is_active),
              busy: busy === "none",
              onPress: () => void select(null),
            },
          ],
        },
      ]
    : [];
  const failure = accounts.data ? undefined : loadFailure("accounts", accounts);
  const add = {
    title: "Add account",
    symbol: "plus" as const,
    onPress: () => {
      navigation.push(route("provider-account", provider.id, "new"));
    },
  };

  return (
    <SettingsPage
      title={provider.name}
      sections={
        failure ? [] : [...refreshError("accounts", accounts), ...sections]
      }
      loading={!accounts.data && !accounts.error}
      onRefresh={accounts.reload}
      empty={
        failure ?? {
          title: "No accounts yet",
          description: provider.description,
          symbol: "person",
          action: { ...add, testID: "empty-add-provider-account" },
        }
      }
      primaryAction={{ ...add, testID: "add-provider-account" }}
      testID="settings-provider-accounts"
    />
  );
}
