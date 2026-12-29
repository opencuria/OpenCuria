import React from "react";
import { ActivityIndicator, StyleSheet, Text, View } from "react-native";
import { Ellipsis, Keyboard } from "lucide-react-native";
import { Button, IconButton } from "../../ui/controls";
import { NativeMenu } from "../../ui/NativeMenu";
import { useTheme } from "../../ui/theme";
import { KeyAccessoryBar } from "../KeyAccessoryBar";
import type { TerminalStatus } from "./terminalSession";
import type { TerminalTheme } from "./terminalTheme";
import {
  TOOLBAR,
  type TerminalKeyboard,
  type TerminalKeys,
  type TerminalMenu,
} from "./useTerminalControls";

const STATUS_LABELS = {
  idle: "Not started",
  starting: "Starting…",
  running: "Running",
  ended: "Ended",
  error: "Unavailable",
} as const;

/** The status line with the options menu. */
export function TerminalStatusBar({
  status,
  interrupted,
  menu,
}: {
  status: TerminalStatus;
  /** The shell runs, but the server cannot be reached. */
  interrupted: boolean;
  menu: TerminalMenu;
}): React.JSX.Element {
  const { theme } = useTheme();
  const statusColors: Partial<Record<TerminalStatus, string>> = {
    running: interrupted ? theme.warning : theme.success,
    error: theme.danger,
  };
  return (
    <View style={[styles.bar, { borderBottomColor: theme.border }]}>
      <View
        style={[
          styles.dot,
          { backgroundColor: statusColors[status] ?? theme.subtleText },
        ]}
      />
      <Text
        style={[styles.status, { color: theme.mutedText }]}
        numberOfLines={1}
        testID="terminal-status"
      >
        {interrupted ? "Reconnecting…" : STATUS_LABELS[status]}
      </Text>
      {status === "starting" || interrupted ? (
        <ActivityIndicator size="small" color={theme.subtleText} />
      ) : null}
      <View style={styles.spacer} />
      <NativeMenu
        label="Terminal options"
        actions={menu.actions}
        onSelect={menu.select}
        style={styles.menu}
        testID="terminal-menu"
      >
        <View style={styles.menuIcon}>
          <Ellipsis size={20} color={theme.text} />
        </View>
      </NativeMenu>
    </View>
  );
}

/** No shell: it failed to start, or the panel has not been shown yet. */
export function TerminalUnavailable({
  failed,
  error,
  onRetry,
}: {
  failed: boolean;
  error: string | null;
  onRetry: () => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <View style={styles.center}>
      <Text style={[styles.title, { color: theme.text }]}>
        {failed ? "Terminal unavailable" : "No terminal"}
      </Text>
      {error ? (
        <Text style={[styles.detail, { color: theme.mutedText }]}>{error}</Text>
      ) : null}
      <Button
        title="Try again"
        variant="secondary"
        compact
        onPress={onRetry}
        style={{ alignSelf: "center" }}
        testID="terminal-retry"
      />
    </View>
  );
}

export function ShellEnded({
  bottomInset,
  onStart,
}: {
  bottomInset: number;
  onStart: () => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <View
      style={[
        styles.ended,
        {
          backgroundColor: theme.surfaceMuted,
          borderColor: theme.border,
          bottom: bottomInset + 16,
        },
      ]}
    >
      <Text style={[styles.status, { color: theme.text }]}>Shell ended</Text>
      <Button
        title="Start new shell"
        variant="secondary"
        compact
        onPress={onStart}
        style={{ alignSelf: "center" }}
        testID="terminal-start"
      />
    </View>
  );
}

/** The key accessory above the keyboard, or the show-keyboard button. */
export function TerminalKeyboardControls({
  keyboard,
  keys,
  showButton,
  bottomInset,
  terminalTheme,
}: {
  keyboard: TerminalKeyboard;
  keys: TerminalKeys;
  /** The shell runs in the visible panel. */
  showButton: boolean;
  bottomInset: number;
  terminalTheme: TerminalTheme;
}): React.JSX.Element | null {
  const { theme } = useTheme();
  if (keyboard.accessoryVisible)
    return (
      <KeyAccessoryBar
        keys={TOOLBAR.map((action) => ({
          id: action.key,
          label: action.label,
          selected:
            action.kind === "modifier" &&
            keys.pendingModifier === action.modifier,
          uppercase: action.kind === "modifier" || action.kind === "clear",
        }))}
        onPress={(id) => {
          const action = TOOLBAR.find((item) => item.key === id);
          if (action) keys.pressKey(action);
        }}
        onDismiss={keyboard.dismiss}
        background={terminalTheme.background}
        foreground={terminalTheme.foreground}
        testIDPrefix="terminal"
      />
    );
  if (!showButton || keyboard.keyboardVisible) return null;
  return (
    <View
      style={[styles.showKeyboard, { bottom: bottomInset + 16 }]}
      pointerEvents="box-none"
    >
      <IconButton
        label="Show keyboard"
        symbol="keyboard"
        icon={<Keyboard size={20} color={theme.text} />}
        tone="floating"
        size={52}
        onPress={keyboard.show}
        testID="terminal-show-keyboard"
      />
    </View>
  );
}

const styles = StyleSheet.create({
  bar: {
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
    paddingLeft: 16,
    paddingRight: 6,
    minHeight: 44,
    borderBottomWidth: StyleSheet.hairlineWidth,
  },
  dot: { width: 8, height: 8, borderRadius: 4 },
  status: { fontSize: 13, fontWeight: "500" },
  spacer: { flex: 1 },
  menu: { width: 44, height: 44 },
  menuIcon: {
    width: 44,
    height: 44,
    alignItems: "center",
    justifyContent: "center",
  },
  center: {
    flex: 1,
    alignItems: "center",
    justifyContent: "center",
    gap: 10,
    paddingHorizontal: 32,
  },
  title: { fontSize: 17, fontWeight: "600" },
  detail: { fontSize: 14, textAlign: "center" },
  ended: {
    position: "absolute",
    alignSelf: "center",
    flexDirection: "row",
    alignItems: "center",
    gap: 12,
    paddingLeft: 16,
    paddingRight: 6,
    paddingVertical: 4,
    borderRadius: 999,
    borderWidth: StyleSheet.hairlineWidth,
  },
  showKeyboard: { position: "absolute", right: 16 },
});
