import React, { useRef } from "react";
import {
  Platform,
  StyleSheet,
  View,
  type StyleProp,
  type ViewStyle,
} from "react-native";
import { MenuView, type MenuComponentRef } from "@react-native-menu/menu";
import { useTheme } from "./theme";
import { definedProps } from "./definedProps";

export interface NativeMenuAction {
  id: string;
  title: string;
  /** Quieter detail, e.g. why the action is disabled. */
  subtitle?: string;
  symbol?: string | undefined;
  destructive?: boolean;
  disabled?: boolean;
  selected?: boolean;
}

/** UIMenu / Android PopupMenu anchored to its actual trigger. */
export function NativeMenu({
  children,
  label,
  accessibilityLabel,
  actions,
  onSelect,
  longPress = false,
  style,
  testID,
}: React.PropsWithChildren<{
  /** Menu title; also the trigger's accessibility label by default. */
  label: string;
  /** Spoken trigger label when it should say more than the menu title. */
  accessibilityLabel?: string;
  actions: NativeMenuAction[];
  onSelect: (id: string) => void;
  longPress?: boolean;
  style?: StyleProp<ViewStyle>;
  testID?: string | undefined;
}>): React.JSX.Element {
  const { theme } = useTheme();
  const menuRef = useRef<MenuComponentRef>(null);
  const menu = (
    <MenuView
      ref={menuRef}
      style={Platform.OS === "android" ? StyleSheet.absoluteFill : style}
      {...definedProps({ testID })}
      title={label}
      themeVariant={theme.scheme}
      shouldOpenOnLongPress={longPress}
      onPressAction={({ nativeEvent }) => {
        onSelect(nativeEvent.event);
      }}
      actions={actions.map(
        ({ id, title, subtitle, symbol, destructive, disabled, selected }) => ({
          id,
          // Android popup menus have no subtitle line.
          title:
            Platform.OS === "android" && subtitle
              ? `${title} · ${subtitle}`
              : title,
          ...definedProps({
            subtitle: Platform.OS === "ios" ? subtitle : undefined,
            image: Platform.OS === "ios" ? symbol : undefined,
            state:
              selected === undefined
                ? undefined
                : selected
                  ? ("on" as const)
                  : ("off" as const),
          }),
          attributes: definedProps({ destructive, disabled }),
        }),
      )}
    >
      <View
        accessible
        accessibilityRole="button"
        accessibilityLabel={accessibilityLabel ?? label}
        style={Platform.OS === "android" ? { flex: 1 } : undefined}
        accessibilityActions={[{ name: "activate" }]}
        onAccessibilityAction={() => menuRef.current?.show?.()}
      >
        {Platform.OS === "android" ? null : children}
      </View>
    </MenuView>
  );
  return Platform.OS === "android" ? (
    <View collapsable={false} style={style}>
      <View
        pointerEvents="none"
        accessibilityElementsHidden
        importantForAccessibility="no-hide-descendants"
      >
        {children}
      </View>
      {menu}
    </View>
  ) : (
    menu
  );
}
