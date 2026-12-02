import React from "react";
import { Stack } from "expo-router";
import { StatusBar } from "expo-status-bar";
import { GestureHandlerRootView } from "react-native-gesture-handler";
import {
  initialWindowMetrics,
  SafeAreaProvider,
} from "react-native-safe-area-context";
import { KeyboardProvider } from "react-native-keyboard-controller";
import { ThemeProvider, useTheme } from "../ui/theme";
import { SessionScope } from "../state/session/SessionContext";
import { NotificationProvider } from "../notifications/NotificationContext";
import { ToastHost } from "../ui/ToastHost";
import { AppsWidgetProvider } from "../widgets/AppsWidgetProvider";

/** The app shell: providers around the router's stack. */
export function RootLayout(): React.JSX.Element {
  return (
    <GestureHandlerRootView style={{ flex: 1 }}>
      <SafeAreaProvider initialMetrics={initialWindowMetrics}>
        <KeyboardProvider>
          <ThemeProvider initialMode="system" persist>
            <NativeStatusBar />
            <SessionScope>
              <NotificationProvider>
                <AppsWidgetProvider>
                  <Stack
                    screenOptions={{ headerShown: false, animation: "fade" }}
                  >
                    <Stack.Screen name="index" />
                  </Stack>
                  <ToastHost />
                </AppsWidgetProvider>
              </NotificationProvider>
            </SessionScope>
          </ThemeProvider>
        </KeyboardProvider>
      </SafeAreaProvider>
    </GestureHandlerRootView>
  );
}

function NativeStatusBar(): React.JSX.Element {
  const { theme } = useTheme();
  return <StatusBar style={theme.scheme === "dark" ? "light" : "dark"} />;
}
