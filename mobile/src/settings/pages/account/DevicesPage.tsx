import React from "react";
import { Alert } from "react-native";
import type { LoginSession } from "@opencuria/client/types/account";
import type {
  NativeFormItemRow,
  NativeFormSection,
} from "../../../ui/NativeForm.types";
import { showFailure, usePageActions } from "../../feedback";
import { formatRelative } from "../../format";
import { useResource } from "../../resources";
import { loadFailure, refreshError } from "../../sections";
import { useSettings } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";

const SIGN_OUT = {
  id: "sign-out",
  title: "Sign out",
  symbol: "rectangle.portrait.and.arrow.right",
  destructive: true,
} as const;
const EVERYWHERE = "everywhere";

/** "Active now", "Active 5m ago", "Active Nov 4, 2026". */
function lastActive(iso: string): string {
  const when = formatRelative(iso);
  return when === "Just now" ? "Active now" : `Active ${when}`;
}

/** A device; the others can be signed out (swipe, menu or overflow). */
function deviceRow(
  session: LoginSession,
  busy: string | null,
  signOut: (session: LoginSession) => void,
): NativeFormItemRow {
  const row: NativeFormItemRow = {
    kind: "item",
    id: `session-${session.id}`,
    testID: `session-${session.id}`,
    title: session.device,
    subtitle: session.current
      ? "This device"
      : lastActive(session.last_used_at),
    busy: busy === session.id,
  };
  if (session.current) return row;
  return {
    ...row,
    disabled: Boolean(busy),
    actions: [{ ...SIGN_OUT, title: `Sign out ${session.device}` }],
    trailingSwipe: [SIGN_OUT],
    onAction: () => {
      signOut(session);
    },
  };
}

function everywhereSection(
  busy: boolean,
  signOutEverywhere: () => void,
): NativeFormSection {
  return {
    id: EVERYWHERE,
    footer: "Signs out every device, this one included.",
    rows: [
      {
        kind: "button",
        id: EVERYWHERE,
        testID: "sign-out-everywhere",
        title: "Sign out everywhere",
        symbol: SIGN_OUT.symbol,
        destructive: true,
        busy,
        disabled: busy,
        onPress: () => {
          Alert.alert(
            "Sign out everywhere?",
            "Every device, this one included, will need to sign in again.",
            [
              { text: "Cancel", style: "cancel" },
              {
                text: "Sign out everywhere",
                style: "destructive",
                onPress: signOutEverywhere,
              },
            ],
          );
        },
      },
    ],
  };
}

/**
 * The devices the user is signed in on, most recently used first: sign out
 * another device, or every device including this one.
 */
export function DevicesPage(): React.JSX.Element {
  const settings = useSettings();
  const account = settings.client.account;
  const sessions = useResource(settings.resources, "login-sessions", () =>
    account.sessions(),
  );
  const { busy, track, run } = usePageActions(sessions.reload);
  const signOut = (session: LoginSession) => {
    Alert.alert(
      `Sign out ${session.device}?`,
      "It will need to sign in again.",
      [
        { text: "Cancel", style: "cancel" },
        {
          text: "Sign out",
          style: "destructive",
          onPress: () =>
            void run(
              session.id,
              () => account.endSession(session.id),
              "Device signed out",
            ),
        },
      ],
    );
  };
  const signOutEverywhere = () =>
    void track(EVERYWHERE, async () => {
      try {
        await settings.signOutEverywhere();
      } catch (cause) {
        showFailure("Could not sign out everywhere", cause);
      }
    });
  const failure = sessions.data ? undefined : loadFailure("devices", sessions);
  const sections: NativeFormSection[] = sessions.data
    ? [
        ...refreshError("devices", sessions),
        {
          id: "devices",
          rows: sessions.data.map((session) =>
            deviceRow(session, busy, signOut),
          ),
        },
        everywhereSection(busy === EVERYWHERE, signOutEverywhere),
      ]
    : [];
  return (
    <SettingsPage
      title="Signed-in devices"
      sections={sections}
      empty={failure}
      loading={!sessions.data && !sessions.error}
      onRefresh={sessions.reload}
      testID="settings-devices"
    />
  );
}
