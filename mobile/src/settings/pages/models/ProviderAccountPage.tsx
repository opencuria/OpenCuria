import React, { useState } from "react";
import { Alert, Linking } from "react-native";
import * as Clipboard from "expo-clipboard";
import {
  providerAccountForm,
  providerAccountPayload,
  providerAccountShareable,
  sharedAccountNote,
  unsharePayload,
  type ProviderAccount,
  type ProviderAccountForm,
  type ProviderAccountInfo,
  type ProviderAccountInput,
} from "@opencuria/chat-core/providerAccounts";
import type {
  NativeFormRow,
  NativeFormSection,
} from "../../../ui/NativeForm.types";
import { showToast } from "../../../ui/toast";
import { errorMessage } from "../../../state/errors";
import { loadFailure } from "../../sections";
import { useSettings, useSettingsNavigation } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { credentialFooter, credentialRows } from "./accountCredentials";
import { useProviderAccounts } from "./resources";
import { useChatGptLogin, type ChatGptLogin } from "./useChatGptLogin";

type Edit = (next: Partial<ProviderAccountForm>) => void;

/** One action at a time; a failure shows a toast. */
function useBusy() {
  const [busy, setBusy] = useState<string | null>(null);
  const run = async (
    id: string,
    action: () => Promise<void>,
    failure: string,
  ) => {
    setBusy(id);
    try {
      await action();
    } catch (cause) {
      showToast({
        title: failure,
        message: errorMessage(cause, "Please try again."),
        tone: "error",
      });
    } finally {
      setBusy(null);
    }
  };
  return { busy, run };
}

/** Asks before a destructive change to an account. */
function confirm(
  prompt: { title: string; message: string; button: string },
  action: () => void,
): void {
  Alert.alert(prompt.title, prompt.message, [
    { text: "Cancel", style: "cancel" },
    { text: prompt.button, style: "destructive", onPress: action },
  ]);
}

/** Saving, unsharing and deleting an account; the list reloads afterwards. */
function useAccountActions(
  provider: ProviderAccountInfo,
  account: ProviderAccount | null,
  finish: (title: string) => Promise<void>,
) {
  const { client } = useSettings();
  const { busy, run } = useBusy();
  const accounts = client.providerAccounts;
  const unshare = (target: ProviderAccount, body: ProviderAccountInput) => {
    confirm(
      {
        title: "Unshare account?",
        message:
          "Unsharing transfers this account to you and immediately interrupts other members' responses using it. They will not switch to another account.",
        button: "Unshare",
      },
      () =>
        void run(
          "unshare",
          async () => {
            await accounts.update(
              provider.id,
              target.id,
              unsharePayload(provider.id, body),
            );
            await finish("Account unshared");
          },
          "Failed to unshare account",
        ),
    );
  };
  const store = (body: ProviderAccountInput) =>
    void run(
      "save",
      async () => {
        if (account) await accounts.update(provider.id, account.id, body);
        else await accounts.create(provider.id, body);
        await finish(account ? "Account saved" : "Account added");
      },
      "Failed to save account",
    );
  const remove = (target: ProviderAccount) => {
    confirm(
      {
        title: `Delete ${target.label}?`,
        message:
          "Deleting this account immediately interrupts responses using it. They will not switch to another account.",
        button: "Delete",
      },
      () =>
        void run(
          "delete",
          async () => {
            await accounts.delete(provider.id, target.id);
            await finish("Account deleted");
          },
          "Failed to delete account",
        ),
    );
  };
  return { busy, unshare, store, remove };
}

type AccountActions = ReturnType<typeof useAccountActions>;

/** The account's name and, for admins where allowed, sharing. */
function accountSection(
  provider: ProviderAccountInfo,
  form: ProviderAccountForm,
  view: { account: ProviderAccount | null; isAdmin: boolean; edit: Edit },
): NativeFormSection {
  const { account, isAdmin, edit } = view;
  const shareable = isAdmin && providerAccountShareable(provider.id);
  const share: NativeFormRow[] = shareable
    ? [
        {
          kind: "toggle",
          id: "shared",
          label: "Share with this organization",
          value: form.shared,
          onChange: (shared: boolean) => {
            edit({ shared });
          },
        },
      ]
    : [];
  const personal = !isAdmin && account?.scope !== "organization";
  return {
    id: "account",
    footer: personal
      ? "Only you can use this account."
      : shareable && form.shared
        ? sharedAccountNote(provider.id)
        : undefined,
    rows: [
      {
        kind: "text",
        id: "label",
        label: "Account name",
        placeholder: "e.g. Personal or Production",
        value: form.label,
        autoFocus: !account,
        onChange: (label) => {
          edit({ label });
        },
      },
      ...share,
    ],
  };
}

/** The device code, ways to enter it, waiting and Cancel. */
function pendingLoginRows(login: ChatGptLogin): NativeFormRow[] {
  return [
    {
      kind: "value",
      id: "user-code",
      label: "Code",
      value: login.userCode,
      monospace: true,
    },
    {
      kind: "button",
      id: "copy-code",
      title: "Copy code",
      symbol: "doc.on.doc",
      onPress: () => {
        void Clipboard.setStringAsync(login.userCode);
        showToast({ title: "Code copied", tone: "success" });
      },
    },
    {
      kind: "button",
      id: "open-authorization",
      title: "Open authorization page",
      symbol: "arrow.up.right.square",
      onPress: () => void Linking.openURL(login.verificationUrl),
    },
    {
      kind: "button",
      id: "waiting",
      title: "Waiting for authorization…",
      busy: true,
      onPress: () => undefined,
    },
    {
      kind: "button",
      id: "cancel-login",
      title: "Cancel",
      onPress: login.cancel,
    },
  ];
}

function loginFooter(login: ChatGptLogin): string {
  if (login.error) return login.error;
  return login.pending
    ? "Enter this code at OpenAI. This page updates when you are signed in."
    : "Use your ChatGPT Plus or Pro subscription. You authorize with OpenAI's device login.";
}

/** ChatGPT connects with OpenAI's device login instead of a secret. */
function chatGptSection(
  login: ChatGptLogin,
  connect: { reconnect: boolean; disabled: boolean; onPress: () => void },
): NativeFormSection {
  return {
    id: "chatgpt",
    title: "ChatGPT",
    footer: loginFooter(login),
    footerTone: login.error ? "danger" : "muted",
    rows: login.pending
      ? pendingLoginRows(login)
      : [
          {
            kind: "button",
            id: "connect-chatgpt",
            testID: "connect-chatgpt",
            title: connect.reconnect
              ? "Reconnect with ChatGPT"
              : "Connect with ChatGPT",
            symbol: "link",
            busy: login.starting,
            disabled: connect.disabled,
            onPress: connect.onPress,
          },
        ],
  };
}

/** Unsharing (admins, shared accounts) and deleting, each on its own. */
function manageSections(
  account: ProviderAccount | null,
  isAdmin: boolean,
  actions: AccountActions & { unshareNow: () => void },
): NativeFormSection[] {
  if (!account?.can_manage) return [];
  const button = (id: string, title: string) => ({
    kind: "button" as const,
    id,
    title,
    busy: actions.busy === id,
    disabled: Boolean(actions.busy),
  });
  const sharing: NativeFormSection[] =
    isAdmin && account.scope === "organization"
      ? [
          {
            id: "sharing",
            rows: [
              {
                ...button("unshare", "Unshare"),
                symbol: "person",
                onPress: actions.unshareNow,
              },
            ],
          },
        ]
      : [];
  // Destructive actions stand alone, last.
  return [
    ...sharing,
    {
      id: "danger",
      rows: [
        {
          ...button("delete", "Delete account"),
          symbol: "trash",
          destructive: true,
          onPress: () => {
            actions.remove(account);
          },
        },
      ],
    },
  ];
}

/**
 * The account being edited (`null` while adding) and its form: a new one,
 * or the stored account's until the first change.
 */
function useAccountForm(
  provider: ProviderAccountInfo,
  accountId: string | null,
  accounts: ProviderAccount[] | undefined,
) {
  const found = accounts?.find((entry) => entry.id === accountId);
  const account = accountId === null ? null : (found ?? null);
  const [edited, setForm] = useState<ProviderAccountForm | null>(null);
  const stored =
    accountId === null
      ? providerAccountForm(provider.id)
      : found && providerAccountForm(provider.id, found);
  const form = edited ?? stored ?? null;
  const edit: Edit = (next) => {
    if (form) setForm({ ...form, ...next });
  };
  return { account, form, edit };
}

/**
 * Saving (asking before unsharing), unsharing and connecting ChatGPT, each
 * from the form's request body; a problem with the form shows a toast.
 */
function useAccountCommands(
  target: {
    provider: ProviderAccountInfo;
    account: ProviderAccount | null;
    form: ProviderAccountForm | null;
  },
  actions: AccountActions,
  login: ChatGptLogin,
) {
  const { isAdmin } = useSettings();
  const { provider, account, form } = target;
  const payload = (): ProviderAccountInput | null => {
    if (!form) return null;
    const result = providerAccountPayload(provider.id, form, {
      isAdmin,
      account,
    });
    if ("error" in result) {
      showToast({ title: result.error, tone: "error" });
      return null;
    }
    return result.payload;
  };
  const unshareNow = () => {
    const body = payload();
    if (body && account) actions.unshare(account, body);
  };
  const save = () => {
    const body = payload();
    if (!body) return;
    const unsharing =
      account?.scope === "organization" && !body.shared && isAdmin;
    if (unsharing) actions.unshare(account, body);
    else actions.store(body);
  };
  const connectChatGpt = () => {
    const label = form?.label.trim();
    if (!label) {
      showToast({ title: "Account name is required.", tone: "error" });
      return;
    }
    void login.start({
      label,
      shared: isAdmin && Boolean(form?.shared),
      ...(account ? { account_id: account.id } : {}),
    });
  };
  return { save, unshareNow, connectChatGpt };
}

/** The account's sections once its form is there. */
function accountSections(
  provider: ProviderAccountInfo,
  form: ProviderAccountForm | null,
  view: {
    account: ProviderAccount | null;
    isAdmin: boolean;
    edit: Edit;
    login: ChatGptLogin;
    connect: { disabled: boolean; onPress: () => void };
    actions: AccountActions & { unshareNow: () => void };
  },
): NativeFormSection[] {
  if (!form) return [];
  const { account, isAdmin, edit } = view;
  return [
    accountSection(provider, form, { account, isAdmin, edit }),
    provider.id === "chatgpt"
      ? chatGptSection(view.login, {
          reconnect: Boolean(account),
          ...view.connect,
        })
      : {
          id: "credentials",
          title: "Credentials",
          footer: credentialFooter(provider.id, form, account),
          rows: credentialRows(provider.id, { form, account, edit }),
        },
    ...manageSections(account, isAdmin, view.actions),
  ];
}

/**
 * Save or Add for those who manage the account; ChatGPT accounts are added
 * by connecting, not by saving.
 */
function saveAction(
  target: {
    provider: ProviderAccountInfo;
    account: ProviderAccount | null;
    form: ProviderAccountForm | null;
  },
  state: { busy: string | null; disabled: boolean; onPress: () => void },
) {
  const { provider, account, form } = target;
  if (!form || (account && !account.can_manage)) return undefined;
  if (provider.id === "chatgpt" && !account) return undefined;
  return {
    title: account ? "Save" : "Add",
    onPress: state.onPress,
    busy: state.busy === "save",
    disabled: state.disabled || Boolean(state.busy),
    testID: "save-provider-account",
  };
}

const UNAVAILABLE = {
  title: "Account unavailable",
  description: "This account no longer exists.",
  symbol: "exclamationmark.triangle",
} as const;

/**
 * Adds or edits a provider account. Secrets are never shown; blank secret
 * fields keep the stored ones. ChatGPT connects with OpenAI's device login.
 */
export function ProviderAccountPage({
  provider,
  accountId,
}: {
  provider: ProviderAccountInfo;
  /** `null` adds an account. */
  accountId: string | null;
}): React.JSX.Element {
  const { client, isAdmin, onCatalogChanged } = useSettings();
  const navigation = useSettingsNavigation();
  const accounts = useProviderAccounts();
  const { account, form, edit } = useAccountForm(
    provider,
    accountId,
    accounts.data,
  );
  const finish = async (title: string) => {
    await accounts.reload();
    onCatalogChanged();
    showToast({ title, tone: "success" });
    navigation.pop();
  };
  const login = useChatGptLogin(client, () => void finish("ChatGPT connected"));
  const actions = useAccountActions(provider, account, finish);

  const { save, unshareNow, connectChatGpt } = useAccountCommands(
    { provider, account, form },
    actions,
    login,
  );

  const named = Boolean(form?.label.trim());
  const sections = accountSections(provider, form, {
    account,
    isAdmin,
    edit,
    login,
    connect: {
      disabled: !named || Boolean(actions.busy),
      onPress: connectChatGpt,
    },
    actions: { ...actions, unshareNow },
  });
  const primaryAction = saveAction(
    { provider, account, form },
    { busy: actions.busy, disabled: !named || login.pending, onPress: save },
  );

  return (
    <SettingsPage
      title={account ? account.label : `New ${provider.name} account`}
      sections={sections}
      loading={!form && !accounts.data && !accounts.error}
      empty={loadFailure("account", accounts) ?? UNAVAILABLE}
      primaryAction={primaryAction}
      testID="settings-provider-account"
    />
  );
}
