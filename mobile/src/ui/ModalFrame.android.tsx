import React from "react";
import { View } from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import type { ModalFrameProps } from "./ModalFrame.types";
import { ScreenToolbar } from "./ScreenToolbar.android";
import { useTheme } from "./theme";

/**
 * Sheets share the chat's canvas: the toolbar and content sit on
 * `theme.background`, close leading, overflow trailing. `form`,
 * `primaryAction` and `largeTitle` are iOS toolbar concerns: on Android
 * `NativeModal` renders the form and the bottom action as `children`.
 */
export function ModalFrame({
  title,
  subtitle,
  onClose,
  actions,
  onAction,
  search,
  children,
}: ModalFrameProps): React.JSX.Element {
  const { theme } = useTheme();
  const insets = useSafeAreaInsets();
  return (
    <View
      style={{
        flex: 1,
        paddingTop: insets.top,
        backgroundColor: theme.background,
      }}
    >
      <ScreenToolbar
        title={title}
        subtitle={subtitle ?? ""}
        showClose={Boolean(onClose)}
        onClose={() => onClose?.()}
        actions={actions}
        onAction={onAction}
        search={search}
      />
      {children}
    </View>
  );
}
