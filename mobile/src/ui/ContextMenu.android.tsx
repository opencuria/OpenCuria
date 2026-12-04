import React, { useCallback, useEffect, useRef, useState } from "react";
import { Animated, StyleSheet, View } from "react-native";
import { Box, DropdownMenu, Host } from "@expo/ui/jetpack-compose";
import { fillMaxSize } from "@expo/ui/jetpack-compose/modifiers";
import type { NativeContextMenuProps } from "./ContextMenu.types";
import { gestureThresholdHaptic } from "../platform/haptics";
import { ActionMenuItem } from "./ActionMenuItem.android";
import { useTheme } from "./theme";

/** How far open content grows on each side, as iOS lifts it, at most 5 %. */
const LIFT_POINTS = 6;
const LIFT_MAX_SCALE = 1.05;

/** The open menu, anchored over the whole content. */
function MenuOverlay({
  actions,
  onSelect,
  onClose,
}: Pick<NativeContextMenuProps, "actions" | "onSelect"> & {
  onClose: () => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <View
      pointerEvents="none"
      accessibilityElementsHidden
      importantForAccessibility="no-hide-descendants"
      style={StyleSheet.absoluteFill}
    >
      <Host
        style={StyleSheet.absoluteFill}
        colorScheme={theme.scheme}
        seedColor={theme.seed}
      >
        <DropdownMenu expanded color={theme.raised} onDismissRequest={onClose}>
          <DropdownMenu.Trigger>
            <Box modifiers={[fillMaxSize()]} />
          </DropdownMenu.Trigger>
          <DropdownMenu.Items>
            {actions.map((action) => (
              <ActionMenuItem
                key={action.id}
                action={action}
                onSelect={(id) => {
                  onClose();
                  onSelect(id);
                }}
              />
            ))}
          </DropdownMenu.Items>
        </DropdownMenu>
      </Host>
    </View>
  );
}

/**
 * Material DropdownMenu anchored to the content, opened by its long press.
 * Like iOS, the press ticks and the content lifts while the menu is open.
 * The anchor only mounts while the menu is open, so rows stay plain views.
 */
export function NativeContextMenu({
  actions,
  onSelect,
  children,
}: NativeContextMenuProps): React.JSX.Element {
  const [open, setOpen] = useState(false);
  const width = useRef(0);
  const [scale] = useState(() => new Animated.Value(1));
  useEffect(() => {
    const lifted = width.current
      ? Math.min(LIFT_MAX_SCALE, 1 + (2 * LIFT_POINTS) / width.current)
      : 1;
    Animated.spring(scale, {
      toValue: open ? lifted : 1,
      speed: 28,
      bounciness: open ? 8 : 0,
      useNativeDriver: true,
    }).start();
  }, [open, scale]);
  const showMenu = useCallback(() => {
    gestureThresholdHaptic();
    setOpen(true);
  }, []);
  return (
    <Animated.View
      collapsable={false}
      onLayout={(event) => {
        width.current = event.nativeEvent.layout.width;
      }}
      style={{ transform: [{ scale }] }}
    >
      {children(showMenu)}
      {open ? (
        <MenuOverlay
          actions={actions}
          onSelect={onSelect}
          onClose={() => {
            setOpen(false);
          }}
        />
      ) : null}
    </Animated.View>
  );
}
