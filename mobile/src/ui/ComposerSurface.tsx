import React from "react";
import { StyleSheet, type StyleProp, type ViewStyle } from "react-native";
import { GLASS_AVAILABLE, GlassSurface } from "./GlassSurface";
import { useTheme } from "./theme";

/**
 * Glass cannot sample glass beneath it, so with liquid glass the sheet stack
 * floats above the composer as its own card. Opaque sheets run under the
 * composer's top edge instead.
 */
export const composerSheetsFloat = GLASS_AVAILABLE;

/**
 * Interactive liquid glass, as on system bars: it reacts to touches and
 * refracts the transcript scrolling beneath. Its content draws in adaptive
 * ink, as the glass turns light or dark with what lies beneath. It is not
 * clipped, so the glass can flex beyond its bounds; earlier iOS versions use
 * an opaque surface.
 */
export function ComposerSurface({
  children,
}: React.PropsWithChildren): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <GlassSurface
      interactive
      adaptiveInk
      glassStyle={styles.surface}
      opaqueStyle={[
        styles.surface,
        styles.opaque,
        { backgroundColor: theme.surfaceMuted },
      ]}
    >
      {children}
    </GlassSurface>
  );
}

/**
 * Card of the composer sheet stack: interactive liquid glass like the
 * composer, rounded all around. Without glass it is an opaque card whose
 * square lower edge runs into the composer.
 */
export function ComposerSheetSurface({
  children,
  style,
}: React.PropsWithChildren<{
  style?: StyleProp<ViewStyle>;
}>): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <GlassSurface
      interactive
      glassStyle={[styles.card, style]}
      opaqueStyle={[
        styles.sheet,
        { backgroundColor: theme.raised, borderColor: theme.border },
        style,
      ]}
    >
      {children}
    </GlassSurface>
  );
}

/** Top edge of a sheet waiting beneath the top one; the stack positions it. */
export function ComposerSheetPeek({
  style,
}: {
  style?: StyleProp<ViewStyle>;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <GlassSurface
      glassStyle={[styles.peek, style]}
      opaqueStyle={[
        styles.peek,
        styles.peekOpaque,
        { backgroundColor: theme.surfaceMuted, borderColor: theme.border },
        style,
      ]}
    />
  );
}

const styles = StyleSheet.create({
  surface: { borderRadius: 28, borderCurve: "continuous", padding: 6 },
  opaque: { overflow: "hidden" },
  // The composer's corners, so the floating card and the composer match.
  card: { borderRadius: 28, borderCurve: "continuous" },
  sheet: {
    borderTopLeftRadius: 22,
    borderTopRightRadius: 22,
    borderCurve: "continuous",
    borderWidth: StyleSheet.hairlineWidth,
    borderBottomWidth: 0,
    shadowColor: "#000000",
    shadowOpacity: 0.1,
    shadowRadius: 12,
    shadowOffset: { width: 0, height: -2 },
  },
  peek: {
    borderTopLeftRadius: 20,
    borderTopRightRadius: 20,
    borderCurve: "continuous",
  },
  peekOpaque: {
    borderWidth: StyleSheet.hairlineWidth,
    borderBottomWidth: 0,
  },
});
