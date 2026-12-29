// Interaction adapted from t3code (https://github.com/pingdotgg/t3code), MIT License,
// Copyright (c) 2026 T3 Tools Inc. See mobile/modules/opencuria-terminal/LICENSE.
import React, {
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type RefObject,
} from "react";
import { Alert, Platform, StyleSheet, View } from "react-native";
import { useTheme } from "../../ui/theme";
import type { WorkspaceToolProps } from "../types";
import { hasNativeTerminalSurface } from "./nativeTerminalModule";
import { createTerminalPasteSession } from "./terminalPaste";
import {
  ShellEnded,
  TerminalKeyboardControls,
  TerminalStatusBar,
  TerminalUnavailable,
} from "./terminalPanelParts";
import {
  getTerminalSession,
  type TerminalClient,
  type TerminalSession,
} from "./terminalSession";
import { TerminalSurface, type TerminalSurfaceHandle } from "./TerminalSurface";
import { terminalThemeFor, type TerminalTheme } from "./terminalTheme";
import {
  useTerminalKeyboard,
  useTerminalKeys,
  useTerminalMenu,
  type TerminalKeys,
  type TerminalMenu,
} from "./useTerminalControls";

/** The terminal needs only the terminal and realtime parts of the client. */
type TerminalPanelProps = Omit<WorkspaceToolProps, "client"> & {
  client: TerminalClient;
};

/** Adds captured terminal output to the chat as a text block. */
function insertCapture(
  text: string,
  insert: ((text: string) => void) | undefined,
) {
  if (!text.trim()) {
    Alert.alert("No terminal output", "There is no visible output to add.");
    return;
  }
  insert?.(`\`\`\`text\n${text.trimEnd()}\n\`\`\`\n`);
}

/** Room for the keyboard and accessory, else the safe area (iOS). */
function surfacePadding(surfaceBottom: number, bottomInset: number): number {
  if (surfaceBottom > 0) return surfaceBottom;
  return Platform.OS === "android" ? 0 : bottomInset;
}

interface ShellSurfaceProps {
  session: TerminalSession;
  /** The session's output generation; a new one remounts the view. */
  generation: number;
  workspaceId: string;
  isRunning: boolean;
  focusRequest: number;
  surfaceBottom: number;
  bottomInset: number;
  keys: TerminalKeys;
  menu: TerminalMenu;
  terminalTheme: TerminalTheme;
  surfaceRef: RefObject<TerminalSurfaceHandle | null>;
  onInsertIntoChat: ((text: string) => void) | undefined;
}

/** The terminal view, padded above the keyboard and its accessory. */
function ShellSurface({
  session,
  generation,
  workspaceId,
  isRunning,
  focusRequest,
  surfaceBottom,
  bottomInset,
  keys,
  menu,
  terminalTheme,
  surfaceRef,
  onInsertIntoChat,
}: ShellSurfaceProps): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <View
      style={[
        styles.fill,
        { paddingBottom: surfacePadding(surfaceBottom, bottomInset) },
      ]}
    >
      <TerminalSurface
        ref={surfaceRef}
        session={session}
        terminalKey={`${workspaceId}:${String(generation)}`}
        fontSize={menu.fontSize}
        theme={terminalTheme}
        scheme={theme.scheme}
        isRunning={isRunning}
        autoFocus={false}
        keyboardFocusRequest={focusRequest}
        captureRequest={menu.captureRequest}
        onCapture={(text) => {
          menu.captured();
          insertCapture(text, onInsertIntoChat);
        }}
        onInput={keys.write}
        onResize={(grid) => {
          session.resize(grid);
        }}
        style={styles.fill}
      />
    </View>
  );
}

/** The workspace's shell session, started while the panel is shown. */
function useTerminalShell(
  client: TerminalClient,
  workspaceId: string,
  active: boolean,
) {
  const session = useMemo(
    () => getTerminalSession(client, workspaceId),
    [client, workspaceId],
  );
  const state = useSyncExternalStore(session.subscribe, session.getSnapshot);
  const isRunning = state.status === "running";
  const [pasteSession] = useState(createTerminalPasteSession);
  useEffect(() => {
    if (active) session.start();
  }, [active, session]);
  useEffect(() => {
    pasteSession.reset(isRunning);
  }, [isRunning, pasteSession, state.terminalId]);
  return { session, state, isRunning, pasteSession };
}

/**
 * Workspace shell with the native libghostty surface, a key accessory above
 * the keyboard (arrows, esc, ctrl/alt, tab, paste, clear) and a show-keyboard
 * button. The shell outlives the sheet; options sit in the panel's menu.
 */
export function TerminalPanel({
  client,
  workspaceId,
  active,
  bottomInset,
  onInsertIntoChat,
}: TerminalPanelProps): React.JSX.Element {
  const { theme } = useTheme();
  const terminalTheme = useMemo(() => terminalThemeFor(theme), [theme]);
  const { session, state, isRunning, pasteSession } = useTerminalShell(
    client,
    workspaceId,
    active,
  );
  const surfaceRef = useRef<TerminalSurfaceHandle>(null);
  const keyboard = useTerminalKeyboard({ active, isRunning, surfaceRef });
  const keys = useTerminalKeys(session, pasteSession);
  const menu = useTerminalMenu({
    session,
    isRunning,
    canAttach: Boolean(onInsertIntoChat) && hasNativeTerminalSurface(),
  });
  const start = () => {
    session.start();
  };
  const failed = state.status === "error";
  return (
    <View
      testID="terminal-panel"
      style={[styles.fill, { backgroundColor: terminalTheme.background }]}
    >
      <TerminalStatusBar
        status={state.status}
        interrupted={state.interrupted}
        menu={menu}
      />
      {failed || (state.status === "idle" && !active) ? (
        <TerminalUnavailable
          failed={failed}
          error={state.error}
          onRetry={start}
        />
      ) : (
        <ShellSurface
          session={session}
          generation={state.generation}
          workspaceId={workspaceId}
          isRunning={isRunning}
          focusRequest={active ? keyboard.focusRequest : 0}
          surfaceBottom={keyboard.surfaceBottom}
          bottomInset={bottomInset}
          keys={keys}
          menu={menu}
          terminalTheme={terminalTheme}
          surfaceRef={surfaceRef}
          onInsertIntoChat={onInsertIntoChat}
        />
      )}
      {state.status === "ended" ? (
        <ShellEnded bottomInset={bottomInset} onStart={start} />
      ) : null}
      <TerminalKeyboardControls
        keyboard={keyboard}
        keys={keys}
        showButton={active && isRunning}
        bottomInset={bottomInset}
        terminalTheme={terminalTheme}
      />
    </View>
  );
}

const styles = StyleSheet.create({
  fill: { flex: 1 },
});
