import { StyleSheet, type PressableProps, type ViewStyle } from "react-native";

/**
 * Resting press state for resolving style callbacks. `hovered` is only typed
 * when Expo's generated web types are loaded, so this stays a non-literal
 * argument that type-checks with and without them.
 */
const RESTING_STATE = { pressed: false, hovered: false };

/**
 * The caller's style as one object (`StyleSheet.flatten` returns undefined
 * for an absent style, which its type does not say).
 */
function flatStyle(style: PressableProps["style"]): ViewStyle {
  const value = typeof style === "function" ? style(RESTING_STATE) : style;
  if (value === null || typeof value !== "object") return {};
  return StyleSheet.flatten(value);
}

/** Keep caller layout while the OS owns the control's paint and shape. */
export function controlLayout(style: PressableProps["style"]): ViewStyle {
  const resolved = flatStyle(style);
  const keys = [
    "flex",
    "flexGrow",
    "flexShrink",
    "flexBasis",
    "alignSelf",
    "width",
    "minWidth",
    "maxWidth",
    "height",
    "minHeight",
    "maxHeight",
    "margin",
    "marginTop",
    "marginBottom",
    "marginHorizontal",
    "marginVertical",
    "marginLeft",
    "marginRight",
    "position",
    "top",
    "right",
    "bottom",
    "left",
    "zIndex",
  ] as const;
  return Object.fromEntries(
    keys
      .filter((key) => resolved[key] !== undefined)
      .map((key) => [key, resolved[key]]),
  );
}

/**
 * Whether a control sized by the caller's layout gets no width from it (e.g.
 * `alignSelf: "center"`). Native hosts then size it to its own label instead.
 */
export function hugsContent(layout: ViewStyle): boolean {
  return (
    layout.alignSelf !== undefined &&
    layout.alignSelf !== "stretch" &&
    layout.width === undefined &&
    layout.flex === undefined &&
    layout.flexGrow === undefined
  );
}

/** Rich labels lay out normally, independently of their native hit surface. */
export function controlContentStyle(style: PressableProps["style"]): ViewStyle {
  const resolved = flatStyle(style);
  const layout = controlLayout(style);
  const sizes = new Set([
    "width",
    "minWidth",
    "maxWidth",
    "height",
    "minHeight",
    "maxHeight",
  ]);
  return Object.fromEntries(
    Object.entries(resolved).filter(
      ([key]) => !(key in layout) || sizes.has(key),
    ),
  );
}
