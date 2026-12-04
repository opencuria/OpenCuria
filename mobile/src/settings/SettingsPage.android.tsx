import React from "react";
import { View } from "react-native";
import { KeyboardAvoidingView as ImeAvoidingView } from "react-native-keyboard-controller";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { visiblePrimaryAction } from "../ui/formStates";
import { ModalPrimaryAction } from "../ui/ModalPrimaryAction.android";
import { NativeForm } from "../ui/NativeForm.android";
import { ScreenToolbar } from "../ui/ScreenToolbar.android";
import { useTheme } from "../ui/theme";
import { useSettingsNavigation } from "./SettingsContext";
import type { SettingsPageProps } from "./SettingsPage.types";

/** Room for an extended floating action button above the last row. */
const FAB_INSET = 88;

/**
 * A Material settings screen on the chat's canvas: the AppCompat toolbar with
 * back (× on the first page) and overflow menu, a grouped Compose list and
 * the main action at the bottom.
 */
export function SettingsPage({
  title,
  sections,
  root,
  primaryAction,
  actions,
  onAction,
  onRefresh,
  empty,
  loading,
  search,
  testID,
}: SettingsPageProps): React.JSX.Element {
  const { theme } = useTheme();
  const insets = useSafeAreaInsets();
  const navigation = useSettingsNavigation();
  // The empty state's own action replaces the main action.
  const primary = visiblePrimaryAction(primaryAction, {
    sections,
    empty,
    loading,
  });
  return (
    <View
      testID={testID}
      style={{
        flex: 1,
        paddingTop: insets.top,
        backgroundColor: theme.background,
      }}
    >
      <ScreenToolbar
        title={title}
        subtitle=""
        showClose
        navigationIcon={root ? "close" : "back"}
        onClose={root ? navigation.close : navigation.pop}
        actions={actions}
        onAction={onAction}
        search={search}
      />
      {/* Edge-to-edge screens do not resize for the keyboard by themselves. */}
      <ImeAvoidingView behavior="padding" automaticOffset style={{ flex: 1 }}>
        <View style={{ flex: 1, paddingBottom: insets.bottom }}>
          <NativeForm
            sections={sections}
            onRefresh={onRefresh}
            empty={empty}
            loading={loading}
            contentInsetBottom={primary?.symbol ? FAB_INSET : 0}
          />
          {primary ? <ModalPrimaryAction action={primary} /> : null}
        </View>
      </ImeAvoidingView>
    </View>
  );
}
