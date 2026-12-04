import React from "react";
import { StyleSheet } from "react-native";
import { GlassSurface } from "./GlassSurface";
import { useTheme } from "./theme";

/**
 * Liquid glass, like a system notification on iOS 26, with adaptive ink;
 * earlier versions use a raised surface with a soft shadow.
 */
export function ToastSurface({
  children,
}: React.PropsWithChildren): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <GlassSurface
      adaptiveInk
      glassStyle={styles.surface}
      opaqueStyle={[
        styles.surface,
        styles.raised,
        { backgroundColor: theme.raised, borderColor: theme.border },
      ]}
    >
      {children}
    </GlassSurface>
  );
}

const styles = StyleSheet.create({
  surface: { borderRadius: 22, borderCurve: "continuous" },
  raised: {
    borderWidth: StyleSheet.hairlineWidth,
    shadowColor: "#000000",
    shadowOpacity: 0.12,
    shadowRadius: 16,
    shadowOffset: { width: 0, height: 6 },
  },
});
