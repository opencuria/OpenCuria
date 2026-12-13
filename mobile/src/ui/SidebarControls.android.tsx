import React from "react";
import { View } from "react-native";
import {
  Button,
  FilledTonalIconButton,
  Host,
  Icon,
  IconButton,
  Spacer,
  Text,
} from "@expo/ui/jetpack-compose";
import {
  fillMaxWidth,
  semantics,
  size,
  width,
} from "@expo/ui/jetpack-compose/modifiers";
import { androidIcon, bundledIcon } from "./androidIcons";
import { SearchField } from "./SearchField.android";
import type {
  AccountButtonProps,
  NewChatButtonProps,
  SidebarIconButtonProps,
  SidebarSearchFieldProps,
} from "./SidebarControls.types";
import { useTheme } from "./theme";

/** A 48 dp tonal circle in its own Compose host, around an icon or initials. */
function TonalCircleButton({
  label,
  onPress,
  testID,
  children,
}: {
  label: string;
  onPress: () => void;
  testID: string | undefined;
  children: React.ReactNode;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <View testID={testID} style={{ width: 48, height: 48 }}>
      <Host
        style={{ width: 48, height: 48 }}
        colorScheme={theme.scheme}
        seedColor={theme.seed}
        ignoreSafeAreaKeyboardInsets
      >
        <FilledTonalIconButton
          onClick={onPress}
          colors={{
            containerColor: theme.surfaceMuted,
            contentColor: theme.text,
          }}
          modifiers={[size(48, 48), semantics({ contentDescription: label })]}
        >
          {children}
        </FilledTonalIconButton>
      </Host>
    </View>
  );
}

/** A tonal Material icon button, e.g. Search. */
export function SidebarIconButton({
  symbol,
  label,
  onPress,
  testID,
}: SidebarIconButtonProps): React.JSX.Element {
  const icon = androidIcon(symbol);
  return (
    <TonalCircleButton label={label} onPress={onPress} testID={testID}>
      {icon ? <Icon source={icon} size={24} /> : null}
    </TonalCircleButton>
  );
}

/** The user's initials on a tonal circle; opens Settings. */
export function AccountButton({
  initials,
  label,
  onPress,
  testID,
}: AccountButtonProps): React.JSX.Element {
  return (
    <TonalCircleButton label={label} onPress={onPress} testID={testID}>
      <Text style={{ typography: "titleMedium", fontWeight: "600" }}>
        {initials}
      </Text>
    </TonalCircleButton>
  );
}

/** A filled Material button with the compose icon, in the text color. */
export function NewChatButton({
  onPress,
  disabled,
  testID,
}: NewChatButtonProps): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <View testID={testID}>
      <Host
        matchContents
        colorScheme={theme.scheme}
        seedColor={theme.seed}
        ignoreSafeAreaKeyboardInsets
      >
        <Button
          onClick={onPress}
          enabled={!disabled}
          colors={{
            containerColor: theme.text,
            contentColor: theme.background,
          }}
          contentPadding={{ start: 18, top: 12, end: 22, bottom: 12 }}
          modifiers={[semantics({ contentDescription: "New chat" })]}
        >
          <Icon source={bundledIcon("pencil")} size={20} />
          <Spacer modifiers={[width(8)]} />
          <Text style={{ typography: "titleMedium", fontWeight: "600" }}>
            New chat
          </Text>
        </Button>
      </Host>
    </View>
  );
}

/** The shared monochrome search pill with a close button beside it. */
export function SidebarSearchField({
  value,
  onChange,
  onCancel,
  placeholder,
  accessibilityLabel,
  testID,
}: SidebarSearchFieldProps): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <View
      testID={testID}
      style={{ flex: 1, flexDirection: "row", alignItems: "center", gap: 4 }}
    >
      <View style={{ flex: 1 }}>
        <SearchField
          search={{ value, onChange, placeholder }}
          accessibilityLabel={accessibilityLabel}
          autoFocus
          modifiers={[fillMaxWidth()]}
        />
      </View>
      <Host
        matchContents
        colorScheme={theme.scheme}
        seedColor={theme.seed}
        ignoreSafeAreaKeyboardInsets
      >
        <IconButton
          onClick={onCancel}
          colors={{ contentColor: theme.text }}
          modifiers={[semantics({ contentDescription: "Cancel" })]}
        >
          <Icon source={bundledIcon("xmark")} size={24} />
        </IconButton>
      </Host>
    </View>
  );
}
