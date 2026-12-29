import React, { useState } from "react";
import { ActivityIndicator, StyleSheet, Text, View } from "react-native";
import { Banner } from "../ui/primitives";
import { Button } from "../ui/controls";
import { useTheme } from "../ui/theme";
import { OfflineAppsButton } from "../apps/OfflineAppsButton";
import { LoginScreen } from "./LoginScreen";
import { MainScreen } from "./MainScreen";
import type { NativeAuthSession } from "../platform/storage";
import type { VersionProblem } from "../state/session/serverVersion";
import { useSession } from "../state/session/SessionContext";

type RootView =
  | { view: "login" | "loading" | "main" }
  | { view: "version"; session: NativeAuthSession; problem: VersionProblem }
  | { view: "error"; session: NativeAuthSession };

type SessionState = ReturnType<typeof useSession>;

/** Which screen a session that is still good calls for. */
function sessionView(
  session: NativeAuthSession,
  { booting, user, error, versionProblem }: SessionState,
): RootView {
  if (versionProblem)
    return { view: "version", session, problem: versionProblem };
  if (!user && booting) return { view: "loading" };
  if (!user || error) return { view: "error", session };
  return { view: "main" };
}

/** Which screen the session's state calls for. */
function rootView(state: SessionState): RootView {
  const { booting, signingIn, session, user, sessionExpired } = state;
  // Signing in keeps the form, its input and its busy action on screen.
  if (signingIn && !user) return { view: "login" };
  if (session && !sessionExpired) return sessionView(session, state);
  return { view: booting && !(session && user) ? "loading" : "login" };
}

/** The profile could not load: retry, open installed apps or sign out. */
function SessionErrorScreen({
  session,
}: {
  session: NativeAuthSession;
}): React.JSX.Element {
  const { booting, client, error, retry, signOut } = useSession();
  const { theme } = useTheme();
  return (
    <View style={[styles.errorScreen, { backgroundColor: theme.background }]}>
      <Banner
        tone="error"
        message={error ?? "Could not load your profile."}
        testID="session-error"
      />
      <View style={styles.actions}>
        <Button
          title="Retry connection"
          variant="primary"
          onPress={() => {
            void retry();
          }}
          busy={booting}
          testID="session-retry"
        />
        <OfflineAppsButton client={client} session={session} />
        <Button
          title="Sign out"
          variant="outline"
          onPress={() => {
            void signOut();
          }}
          testID="session-sign-out"
        />
      </View>
    </View>
  );
}

/** The app and its server do not work together: which of them to update. */
function VersionScreen({
  session,
  problem,
}: {
  session: NativeAuthSession;
  problem: VersionProblem;
}): React.JSX.Element {
  const { client, checkVersion, signOut } = useSession();
  const { theme } = useTheme();
  const [checking, setChecking] = useState(false);
  return (
    <View
      style={[styles.errorScreen, { backgroundColor: theme.background }]}
      testID="version-screen"
    >
      <View style={styles.explanation}>
        <Text
          accessibilityRole="header"
          style={[styles.title, { color: theme.text }]}
        >
          {problem.title}
        </Text>
        <Text style={[styles.message, { color: theme.mutedText }]}>
          {problem.message}
        </Text>
      </View>
      <View style={styles.actions}>
        <Button
          title="Check again"
          variant="primary"
          onPress={() => {
            setChecking(true);
            void checkVersion().finally(() => {
              setChecking(false);
            });
          }}
          busy={checking}
          testID="version-check"
        />
        <OfflineAppsButton client={client} session={session} />
        <Button
          title="Sign out"
          variant="outline"
          onPress={() => {
            void signOut();
          }}
          testID="version-sign-out"
        />
      </View>
    </View>
  );
}

/** The screen at `/`: login, the session's loading, version or error state, or the main screen. */
export function RootScreen(): React.JSX.Element {
  const root = rootView(useSession());
  const { theme } = useTheme();
  switch (root.view) {
    case "login":
      return <LoginScreen />;
    case "loading":
      return (
        <View style={[styles.loading, { backgroundColor: theme.background }]}>
          <ActivityIndicator color={theme.primary} />
        </View>
      );
    case "error":
      return <SessionErrorScreen session={root.session} />;
    case "version":
      return <VersionScreen session={root.session} problem={root.problem} />;
    case "main":
      return <MainScreen />;
  }
}

const styles = StyleSheet.create({
  loading: { flex: 1, justifyContent: "center", alignItems: "center" },
  errorScreen: {
    flex: 1,
    justifyContent: "center",
    paddingHorizontal: 22,
    gap: 18,
  },
  explanation: { gap: 8 },
  title: { fontSize: 24, lineHeight: 30, fontWeight: "700" },
  message: { fontSize: 16, lineHeight: 23 },
  // Stacked: native buttons stretch across their container; in a row they
  // would get no width and stay invisible.
  actions: { gap: 12 },
});
