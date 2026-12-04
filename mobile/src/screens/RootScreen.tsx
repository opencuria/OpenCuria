import React from "react";
import { ActivityIndicator, StyleSheet, View } from "react-native";
import { Banner } from "../ui/primitives";
import { Button } from "../ui/controls";
import { useTheme } from "../ui/theme";
import { OfflineAppsButton } from "../apps/OfflineAppsButton";
import { LoginScreen } from "./LoginScreen";
import { MainScreen } from "./MainScreen";
import { useSession } from "../state/session/SessionContext";

type RootView = "login" | "loading" | "error" | "main";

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
  if (signingIn && !user) return "login";
  if (booting && (!session || !user)) return "loading";
  if (sessionExpired || !session) return "login";
  if (error || !user) return "error";
  return "main";
}

/** The profile could not load: retry, open installed apps or sign out. */
function SessionErrorScreen(): React.JSX.Element {
  const { booting, session, client, error, retry, signOut } = useSession();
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
  const session = useSession();
  const { theme } = useTheme();
  switch (rootView(session)) {
    case "login":
      return <LoginScreen />;
    case "loading":
      return (
        <View style={[styles.loading, { backgroundColor: theme.background }]}>
          <ActivityIndicator color={theme.primary} />
        </View>
      );
    case "error":
      return <SessionErrorScreen />;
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
