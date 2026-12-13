import React from "react";
import { ActivityIndicator, StyleSheet, View } from "react-native";
import { Banner } from "../ui/primitives";
import { Button } from "../ui/controls";
import { useTheme } from "../ui/theme";
import { OfflineAppsButton } from "../apps/OfflineAppsButton";
import { LoginScreen } from "./LoginScreen";
import { MainScreen } from "./MainScreen";
import type { NativeAuthSession } from "../platform/storage";
import { useSession } from "../state/session/SessionContext";

type RootView =
  | { view: "login" | "loading" | "main" }
  | { view: "error"; session: NativeAuthSession };

/** Which screen the session's state calls for. */
function rootView({
  booting,
  signingIn,
  session,
  user,
  error,
  sessionExpired,
}: ReturnType<typeof useSession>): RootView {
  // Signing in keeps the form, its input and its busy action on screen.
  if (signingIn && !user) return { view: "login" };
  if (booting && (!session || !user)) return { view: "loading" };
  if (sessionExpired || !session) return { view: "login" };
  if (error || !user) return { view: "error", session };
  return { view: "main" };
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

/** The screen at `/`: login, the session's loading or error state, or the main screen. */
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
  // Stacked: native buttons stretch across their container; in a row they
  // would get no width and stay invisible.
  actions: { gap: 12 },
});
