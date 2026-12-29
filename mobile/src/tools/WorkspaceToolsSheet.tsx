import React, { useState } from "react";
import { Modal, Platform, StyleSheet, View } from "react-native";
import { GestureHandlerRootView } from "react-native-gesture-handler";
import { StatusBar } from "expo-status-bar";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { SegmentedControl } from "@expo/ui/community/segmented-control";
import { X } from "lucide-react-native";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type { MediaCache } from "../platform/media";
import { IconButton } from "../ui/controls";
import { NativeSegmentedPicker } from "../ui/selection";
import { ToastHost } from "../ui/ToastHost";
import { RecordingOverlay } from "../components/RecordingOverlay";
import { useTheme } from "../ui/theme";
import { TOOL_PANELS } from "./panels";
import type { WorkspaceToolId, WorkspaceToolProps } from "./types";

const TOOLS: { id: WorkspaceToolId; label: string }[] = [
  { id: "git", label: "Git" },
  { id: "desktop", label: "Desktop" },
  { id: "terminal", label: "Terminal" },
  { id: "files", label: "Files" },
];
const SUPPORTED_ORIENTATIONS: ("portrait" | "landscape")[] = [
  "portrait",
  "landscape",
];
/** The sections hug the trailing edge. */
const SEGMENTS_MAX_WIDTH = Platform.OS === "ios" ? 320 : 400;

export interface WorkspaceToolsSheetProps {
  visible: boolean;
  onClose: () => void;
  client: OpenCuriaClient;
  workspaceId: string;
  workspaceName: string;
  media: MediaCache | null;
  onInsertIntoChat?: ((text: string) => void) | undefined;
  /** The section each presentation starts on; Git by default. */
  initialTool?: WorkspaceToolId | undefined;
  /** An agent asked the user to take the desktop over. */
  desktopControlRequested?: boolean | undefined;
}

/**
 * The section on screen and the sections mounted so far; every presentation
 * starts on the initial section again.
 */
function useToolSections(visible: boolean, initialTool: WorkspaceToolId) {
  const [tool, setTool] = useState<WorkspaceToolId>(initialTool);
  const [mounted, setMounted] = useState<ReadonlySet<WorkspaceToolId>>(
    () => new Set([initialTool]),
  );
  // Set by the visible panel, e.g. the desktop on a phone turned sideways.
  const [fullscreen, setFullscreen] = useState(false);
  const [shown, setShown] = useState(visible);
  if (shown !== visible) {
    setShown(visible);
    setTool(initialTool);
    setMounted(new Set([initialTool]));
    setFullscreen(false);
  }
  const choose = (next: WorkspaceToolId) => {
    setTool(next);
    setMounted((current) =>
      current.has(next) ? current : new Set([...current, next]),
    );
  };
  return { tool, choose, mounted, fullscreen, setFullscreen };
}

/** Close leading, the sections trailing. */
function ToolsHeader({
  tool,
  choose,
  onClose,
}: {
  tool: WorkspaceToolId;
  choose: (tool: WorkspaceToolId) => void;
  onClose: () => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  const insets = useSafeAreaInsets();
  return (
    <View
      testID="workspace-tools-header"
      style={[
        styles.header,
        { paddingTop: insets.top + (Platform.OS === "ios" ? 4 : 6) },
      ]}
    >
      <IconButton
        label="Close"
        symbol="xmark"
        icon={<X size={22} color={theme.text} />}
        tone="floating"
        onPress={onClose}
        testID="workspace-tools-close"
      />
      {Platform.OS === "android" ? (
        // Material's SegmentedButton reserves a checkmark per segment, so
        // four labels wrap on phones; the app's Compose row does not.
        <View style={styles.segments}>
          <NativeSegmentedPicker
            label="Workspace tools"
            value={tool}
            options={TOOLS.map((item) => ({
              value: item.id,
              label: item.label,
            }))}
            onChange={(value) => {
              const next = TOOLS.find((item) => item.id === value);
              if (next) choose(next.id);
            }}
            testID="workspace-tools-sections"
          />
        </View>
      ) : (
        <SegmentedControl
          values={TOOLS.map((item) => item.label)}
          selectedIndex={TOOLS.findIndex((item) => item.id === tool)}
          appearance={theme.scheme}
          onChange={({ nativeEvent }) => {
            const next = TOOLS[nativeEvent.selectedSegmentIndex]?.id;
            if (next) choose(next);
          }}
          style={styles.segments}
          testID="workspace-tools-sections"
        />
      )}
    </View>
  );
}

/** Mounted sections stacked; only the one on screen takes touches. */
function ToolPanels({
  tool,
  mounted,
  panel,
}: {
  tool: WorkspaceToolId;
  mounted: ReadonlySet<WorkspaceToolId>;
  panel: Omit<WorkspaceToolProps, "active">;
}): React.JSX.Element {
  return (
    <View style={styles.content}>
      {TOOLS.filter((item) => mounted.has(item.id)).map((item) => {
        const Panel = TOOL_PANELS[item.id];
        const active = tool === item.id;
        return (
          <View
            key={item.id}
            testID={`workspace-tools-${item.id}`}
            pointerEvents={active ? "auto" : "none"}
            accessibilityElementsHidden={!active}
            importantForAccessibility={active ? "auto" : "no-hide-descendants"}
            style={[StyleSheet.absoluteFill, active ? null : styles.hidden]}
          >
            <Panel {...panel} active={active} />
          </View>
        );
      })}
    </View>
  );
}

/**
 * Git, Desktop, Terminal and Files of the chat's workspace in a full-screen
 * native sheet: UIKit full-screen presentation on iOS, a system dialog on
 * Android. Close sits leading, the sections trailing; Git opens first
 * unless the host names another section (e.g. the desktop an agent asked
 * the user to take over). Sections mount on first use and stay alive while
 * the sheet is open.
 */
export function WorkspaceToolsSheet({
  visible,
  onClose,
  client,
  workspaceId,
  workspaceName,
  media,
  onInsertIntoChat,
  initialTool = "git",
  desktopControlRequested,
}: WorkspaceToolsSheetProps): React.JSX.Element | null {
  const { theme } = useTheme();
  const insets = useSafeAreaInsets();
  const sections = useToolSections(visible, initialTool);
  if (!visible) return null;
  return (
    <Modal
      visible
      statusBarTranslucent
      navigationBarTranslucent
      animationType="slide"
      presentationStyle={Platform.OS === "ios" ? "fullScreen" : undefined}
      // The desktop also works in landscape.
      supportedOrientations={SUPPORTED_ORIENTATIONS}
      onRequestClose={onClose}
    >
      {/* Android keeps its bar: keyboard-controller's status bar module hides
          only the activity window's, not this modal's (content stays below). */}
      <StatusBar
        hidden={sections.fullscreen}
        style={theme.scheme === "dark" ? "light" : "dark"}
        animated
      />
      {/* Android modals need their own gesture root (desktop trackpad). */}
      <GestureHandlerRootView
        testID="workspace-tools-sheet"
        accessibilityViewIsModal
        onAccessibilityEscape={onClose}
        style={[styles.root, { backgroundColor: theme.background }]}
      >
        {/* A full-screen panel keeps its place (no remount, e.g. desktop). */}
        {sections.fullscreen ? null : (
          <ToolsHeader
            tool={sections.tool}
            choose={sections.choose}
            onClose={onClose}
          />
        )}
        <ToolPanels
          tool={sections.tool}
          mounted={sections.mounted}
          panel={{
            client,
            workspaceId,
            workspaceName,
            media,
            bottomInset: insets.bottom,
            onInsertIntoChat,
            desktopControlRequested,
            onFullscreenChange: sections.setFullscreen,
          }}
        />
        {/* The tools cover the composer: a running recording shows here. */}
        <RecordingOverlay />
        <ToastHost />
      </GestureHandlerRootView>
    </Modal>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1 },
  header: {
    flexDirection: "row",
    alignItems: "center",
    paddingHorizontal: 12,
    paddingBottom: 8,
    gap: 12,
  },
  segments: { flex: 1, maxWidth: SEGMENTS_MAX_WIDTH, marginLeft: "auto" },
  content: { flex: 1 },
  hidden: { opacity: 0 },
});
