import React from "react";
import { Modal, Platform, View } from "react-native";
import { GestureHandlerRootView } from "react-native-gesture-handler";
import { RecordingOverlay } from "../components/RecordingOverlay";
import type { NativeMenuAction } from "../ui/NativeMenu";
import { definedProps } from "../ui/definedProps";
import { ModalFrame } from "../ui/ModalFrame";
import { ToastHost } from "../ui/ToastHost";
import { useTheme } from "../ui/theme";

export interface ToolDetailSheetProps {
  visible: boolean;
  onClose: () => void;
  title: string;
  /** Second header line, such as the containing folder or the diff side. */
  subtitle?: string | undefined;
  /** Overflow ("…") menu at the trailing edge of the native header. */
  actions?: NativeMenuAction[] | undefined;
  onAction?: ((id: string) => void) | undefined;
  /** Content owns its scrolling (source views, diffs, lists). */
  children: React.ReactNode;
  testID?: string;
}

/**
 * Viewer presented above the tools sheet, e.g. a file or a diff: a UIKit page
 * sheet with a native navigation bar on iOS (swipe down closes it) and a
 * full-screen system dialog with an AppCompat toolbar on Android. It covers
 * the composer, so a running recording's bar floats here.
 */
export function ToolDetailSheet({
  visible,
  onClose,
  title,
  subtitle,
  actions,
  onAction,
  children,
  testID,
}: ToolDetailSheetProps): React.JSX.Element | null {
  const { theme } = useTheme();
  if (!visible) return null;
  return (
    <Modal
      visible
      statusBarTranslucent
      navigationBarTranslucent
      animationType="slide"
      presentationStyle={Platform.OS === "ios" ? "pageSheet" : undefined}
      onRequestClose={onClose}
    >
      {/* Modals need their own gesture root (pointing, taps on lines). */}
      <GestureHandlerRootView style={{ flex: 1 }}>
        <ModalFrame
          title={title}
          onClose={onClose}
          {...definedProps({ subtitle, actions, onAction })}
        >
          <View
            testID={testID}
            accessibilityViewIsModal
            onAccessibilityEscape={onClose}
            style={{ flex: 1, backgroundColor: theme.background }}
          >
            {children}
          </View>
        </ModalFrame>
        <RecordingOverlay />
        <ToastHost />
      </GestureHandlerRootView>
    </Modal>
  );
}
