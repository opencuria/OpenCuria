import React from "react";
import {
  ActivityIndicator,
  Pressable,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { Ellipsis } from "lucide-react-native";
import { NativeMenu, type NativeMenuAction } from "../../ui/NativeMenu";
import { useTheme } from "../../ui/theme";
import type { DesktopStatus, StatusTone } from "./desktopStatus";

const STATUS_BAR_HEIGHT = 44;

export interface DesktopStatusBarProps {
  status: DesktopStatus;
  zoomLevel: number;
  onFit: () => void;
  /** Computer Use drives the connected desktop: Take control is offered. */
  takeControl: { busy: boolean; onPress: () => void } | null;
  menu: { actions: NativeMenuAction[]; onSelect: (id: string) => void };
}

function useToneColor(tone: StatusTone): string {
  const { theme } = useTheme();
  const colors: Record<StatusTone, string> = {
    muted: theme.subtleText,
    danger: theme.danger,
    warning: theme.warning,
    success: theme.success,
  };
  return colors[tone];
}

/** Small inline actions of the bar: zoom level, Take control. */
function usePillStyle() {
  const { theme } = useTheme();
  return ({ pressed }: { pressed: boolean }) => [
    styles.pill,
    { backgroundColor: theme.controlFill, opacity: pressed ? 0.6 : 1 },
  ];
}

function ZoomPill({
  zoomLevel,
  onFit,
}: Pick<DesktopStatusBarProps, "zoomLevel" | "onFit">): React.JSX.Element {
  const { theme } = useTheme();
  const pill = usePillStyle();
  const zoom = zoomLevel.toFixed(1);
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={`Zoom ${zoom} times. Fit to screen`}
      onPress={onFit}
      style={pill}
      testID="desktop-zoom"
    >
      <Text style={[styles.pillLabel, styles.zoomLabel, { color: theme.text }]}>
        {`${zoom}×`}
      </Text>
    </Pressable>
  );
}

/** The screen stays fully visible and read-only while Computer Use drives it. */
function TakeControlPill({
  busy,
  onPress,
}: NonNullable<DesktopStatusBarProps["takeControl"]>): React.JSX.Element {
  const { theme } = useTheme();
  const pill = usePillStyle();
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel="Take control"
      accessibilityHint="Stops Computer Use so you can use the desktop"
      accessibilityState={{ disabled: busy }}
      disabled={busy}
      onPress={onPress}
      style={pill}
      testID="desktop-take-control"
    >
      <Text style={[styles.pillLabel, { color: theme.primary }]}>
        Take control
      </Text>
    </Pressable>
  );
}

/** The connection status, zoom, Take control and the desktop options. */
export function DesktopStatusBar({
  status,
  zoomLevel,
  onFit,
  takeControl,
  menu,
}: DesktopStatusBarProps): React.JSX.Element {
  const { theme } = useTheme();
  const color = useToneColor(status.tone);
  return (
    <View style={[styles.bar, { borderBottomColor: theme.border }]}>
      <View style={[styles.dot, { backgroundColor: color }]} />
      <Text
        style={[styles.status, { color: theme.mutedText }]}
        numberOfLines={1}
        testID="desktop-status"
      >
        {status.label}
      </Text>
      {status.busy ? (
        <ActivityIndicator size="small" color={theme.subtleText} />
      ) : null}
      <View style={styles.spacer} />
      {zoomLevel > 1 ? <ZoomPill zoomLevel={zoomLevel} onFit={onFit} /> : null}
      {takeControl ? <TakeControlPill {...takeControl} /> : null}
      <NativeMenu
        label="Desktop options"
        actions={menu.actions}
        onSelect={menu.onSelect}
        style={styles.menu}
        testID="desktop-menu"
      >
        <View style={styles.menuIcon}>
          <Ellipsis size={20} color={theme.text} />
        </View>
      </NativeMenu>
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
    height: STATUS_BAR_HEIGHT,
    borderBottomWidth: StyleSheet.hairlineWidth,
  },
  dot: { width: 8, height: 8, borderRadius: 4 },
  status: { fontSize: 13, fontWeight: "500", flexShrink: 1 },
  spacer: { flex: 1 },
  pill: {
    height: 28,
    minWidth: 44,
    paddingHorizontal: 10,
    borderRadius: 14,
    alignItems: "center",
    justifyContent: "center",
  },
  pillLabel: { fontSize: 13, fontWeight: "600" },
  zoomLabel: { fontVariant: ["tabular-nums"] },
  menu: { width: 44, height: 44 },
  menuIcon: {
    width: 44,
    height: 44,
    alignItems: "center",
    justifyContent: "center",
  },
});
