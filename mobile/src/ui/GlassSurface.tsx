import React from "react";
import { View, type StyleProp, type ViewStyle } from "react-native";
import { GlassView, isGlassEffectAPIAvailable } from "expo-glass-effect";
import { AdaptiveInkScope } from "./ink";
import { useTheme } from "./theme";

/** Liquid glass is available (iOS 26 and later). */
export const GLASS_AVAILABLE = isGlassEffectAPIAvailable();

export interface GlassSurfaceProps {
  glassStyle: StyleProp<ViewStyle>;
  /** The surface where liquid glass is unavailable. */
  opaqueStyle: StyleProp<ViewStyle>;
  /** Reacts to touches, as on system bars. */
  interactive?: boolean;
  /** The content draws in adaptive ink, as the glass turns light or dark. */
  adaptiveInk?: boolean;
  children?: React.ReactNode;
}

/** Liquid glass in the theme's color scheme, or an opaque surface before iOS 26. */
export function GlassSurface({
  glassStyle,
  opaqueStyle,
  interactive = false,
  adaptiveInk = false,
  children,
}: GlassSurfaceProps): React.JSX.Element {
  const { theme } = useTheme();
  if (!GLASS_AVAILABLE) return <View style={opaqueStyle}>{children}</View>;
  return (
    <GlassView
      isInteractive={interactive}
      glassEffectStyle="regular"
      colorScheme={theme.scheme}
      style={glassStyle}
    >
      {adaptiveInk ? <AdaptiveInkScope>{children}</AdaptiveInkScope> : children}
    </GlassView>
  );
}
