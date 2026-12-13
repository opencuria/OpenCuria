import React, { useEffect, useState } from "react";
import { ActivityIndicator, StyleSheet, Text } from "react-native";
import Animated, { useAnimatedStyle } from "react-native-reanimated";
import { appScope } from "../state/session/accountScope";
import { CompanionSheet } from "../apps/companion/CompanionSheet";
import { lastCompanionChat } from "../apps/companion/companionMemory";
import { useChromeTopInset, useHiddenBottom } from "../ui/chromeInset";
import { SheetStack } from "../ui/SheetStack";
import { useTheme } from "../ui/theme";
import { useSession } from "../state/session/SessionContext";
import {
  appMenu,
  useBackClose,
  useCompanionLayer,
  useCompanionSheet,
  useMenuTriggers,
} from "../apps/companion/useCompanionChrome";
import { CompanionWorkspace, type SheetState } from "./CompanionWorkspace";

/** What the native runtime tells the companion about the open app. */
export interface AppCompanionProps {
  appId: string;
  appName: string;
  versionId?: string;
  versionName?: string;
  /** The app's workspace, when the install knows it. */
  workspaceId?: string | null;
  /** `appScope` of the account the app was installed for. */
  scope?: string | null;
  /** `file://` URI of the app's icon. */
  iconUri?: string | null;
  /** Open right away (a menu trigger created the companion). */
  open?: boolean;
}

/**
 * The app's workspace. Installs from before the companion did not keep
 * theirs, so it is looked up; `failed` when the app has none.
 */
function useAppWorkspace(
  appId: string,
  known: string | null | undefined,
  enabled: boolean,
) {
  const { client } = useSession();
  const [workspaceId, setWorkspaceId] = useState(known ?? null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (workspaceId || !client || !enabled) return;
    let alive = true;
    client.apps
      .get(appId)
      .then((app) => {
        if (!alive) return;
        if (app.workspace_id) setWorkspaceId(app.workspace_id);
        else setFailed(true);
      })
      .catch(() => {
        if (alive) setFailed(true);
      });
    return () => {
      alive = false;
    };
  }, [client, enabled, appId, workspaceId]);
  return { workspaceId, failed };
}

/** The companion chat this account had open last; `undefined` while loading. */
function useInitialSession(account: string | null, appId: string) {
  const [initial, setInitial] = useState<string | null | undefined>(undefined);
  useEffect(() => {
    if (!account) return;
    let alive = true;
    void lastCompanionChat(account, appId).then((id) => {
      if (alive) setInitial(id);
    });
    return () => {
      alive = false;
    };
  }, [account, appId]);
  return initial;
}

/** Why the companion cannot chat; `null` while it is still loading. */
function shellMessage(state: {
  signedIn: boolean;
  booting: boolean;
  ownAccount: boolean;
  lookupFailed: boolean;
  offline: boolean;
}): string | null {
  if (!state.signedIn)
    return state.booting
      ? null
      : "Sign in to OpenCuria to chat about this app.";
  if (!state.ownAccount)
    return "This app was installed with another OpenCuria account. Switch to that account to chat about it.";
  if (state.offline)
    return "You’re offline. Chatting about this app needs a connection to OpenCuria.";
  return state.lookupFailed
    ? "The workspace this app comes from is no longer available."
    : null;
}

/** The signed-in account as installs record it; `null` signed out. */
function useCompanionAccount(): string | null {
  const { client, session, user } = useSession();
  if (!user) return null;
  return appScope(client?.api.baseUrl ?? "", session?.organizationId, user.id);
}

/**
 * What the companion can show: the workspace chat once the account, its
 * workspace and the last chat are known, otherwise why it cannot chat.
 */
function useCompanionTarget(props: AppCompanionProps) {
  const { user, offline, booting } = useSession();
  const account = useCompanionAccount();
  const ownAccount = !props.scope || props.scope === account;
  const { workspaceId, failed } = useAppWorkspace(
    props.appId,
    props.workspaceId,
    ownAccount && !offline,
  );
  const initialSession = useInitialSession(account, props.appId);
  const ready =
    account && ownAccount && workspaceId && initialSession !== undefined
      ? { account, workspaceId, initialSessionId: initialSession }
      : null;
  const message = shellMessage({
    signedIn: Boolean(user),
    booting,
    ownAccount,
    lookupFailed: failed,
    offline,
  });
  return { ready, message };
}

/**
 * The app companion: a sheet over an open app with OpenCuria's chat for the
 * app's workspace, and "Record" to talk while using the app. Rendered by
 * OpenCuria's own React instance (`AppRegistry` name `OpenCuriaAppCompanion`)
 * into a layer above the app; the layer passes touches to the app wherever
 * the companion shows nothing (`setCompanionTouchMode`).
 */
export function AppCompanionScreen(
  props: AppCompanionProps,
): React.JSX.Element {
  const sheet = useCompanionSheet(props.open ?? true);
  const { ready, message } = useCompanionTarget(props);
  if (ready)
    return (
      <CompanionWorkspace
        appId={props.appId}
        appName={props.appName}
        versionName={props.versionName}
        sheet={sheet}
        {...ready}
      />
    );
  return <CompanionShell {...props} sheet={sheet} message={message} />;
}

/** The sheet without a chat: signed out, another account, or still loading. */
function CompanionShell({
  appName,
  versionName,
  sheet,
  message,
}: AppCompanionProps & {
  sheet: SheetState;
  message: string | null;
}): React.JSX.Element {
  useCompanionLayer(sheet.shown, null);
  useBackClose(sheet.shown ? () => (sheet.hide(), true) : null);
  const triggers = useMenuTriggers();
  return (
    <CompanionSheet
      open={sheet.open}
      detent="half"
      onDetentChange={() => undefined}
      onDismiss={sheet.hide}
      onHidden={sheet.hidden}
      barHeight={sheet.barHeight}
      testID="companion-sheet"
    >
      <SheetStack
        root={{
          title: appName,
          subtitle: versionName ? `Version ${versionName}` : undefined,
          testID: "companion-app",
          menu: appMenu({
            triggers: triggers.value,
            onTriggers: triggers.set,
            onReload: sheet.hide,
          }),
          children: <ShellMessage message={message} />,
        }}
        detailShown={false}
        onDetailShownChange={() => undefined}
        onBarHeight={sheet.setBarHeight}
      />
    </CompanionSheet>
  );
}

/** Centered in what the sheet shows of itself, below its bar. */
function ShellMessage({ message }: { message: string | null }) {
  const { theme } = useTheme();
  const top = useChromeTopInset();
  const hiddenBottom = useHiddenBottom();
  const visible = useAnimatedStyle(() => ({
    paddingBottom: Math.max(0, hiddenBottom.value),
  }));
  return (
    <Animated.View style={[styles.shell, { paddingTop: top }, visible]}>
      {message ? (
        <Text style={[styles.shellText, { color: theme.mutedText }]}>
          {message}
        </Text>
      ) : (
        <ActivityIndicator color={theme.mutedText} />
      )}
    </Animated.View>
  );
}

const styles = StyleSheet.create({
  shell: {
    flex: 1,
    alignItems: "center",
    justifyContent: "center",
    paddingHorizontal: 32,
  },
  shellText: { fontSize: 15, lineHeight: 21, textAlign: "center" },
});
