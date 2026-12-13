/** SwiftUI styles and small building blocks of `NativeForm` rows. */
import React from "react";
import { isLiquidGlassAvailable } from "expo-glass-effect";
import {
  Button,
  Circle,
  HStack,
  Image,
  ProgressView,
  Text,
} from "@expo/ui/swift-ui";
import {
  accessibilityHidden,
  accessibilityLabel,
  aspectRatio,
  background,
  buttonStyle,
  clipShape,
  contentShape,
  controlSize,
  disabled,
  font,
  foregroundStyle,
  frame,
  lineLimit,
  multilineTextAlignment,
  padding,
  resizable,
  shapes,
  tag,
  tint,
  type ModifierConfig,
} from "@expo/ui/swift-ui/modifiers";
import type { NativeSymbol } from "../controls.types";
import type {
  NativeFormStatus,
  NativeFormSwipeAction,
} from "../NativeForm.types";
import { actionFill, statusColor } from "../statusColors";
import { useTheme } from "../theme";
import {
  accessoryLabel,
  toneColor,
  type AccessoryButtonProps,
  type StatusLineProps,
} from "./shared";
import { definedProps } from "../definedProps";

/** Glass on iOS 26 for floating controls; bordered styles before it. */
const GLASS = isLiquidGlassAvailable();
export const QUICK_ACTION_STYLE = GLASS ? "glass" : "bordered";
export const PROMINENT_STYLE = GLASS ? "glassProminent" : "borderedProminent";

/** Row background of hero and profile rows, which sit on the canvas. */
export const CLEAR = "#00000000";

/** Modifiers every row adds at its top level, e.g. the card background. */
export type RowSurface = ModifierConfig[];

/** One segment of a segmented picker. */
interface Segment {
  value: string;
  label: string;
  /** Spoken label when the visible one is abbreviated. */
  accessibilityLabel?: string | undefined;
}

/** A segmented picker's segments, tagged with their values. */
export function segmentTags(segments: readonly Segment[]): React.JSX.Element[] {
  return segments.map((segment) => (
    <Text
      key={segment.value}
      modifiers={[
        tag(segment.value),
        ...(segment.accessibilityLabel
          ? [accessibilityLabel(segment.accessibilityLabel)]
          : []),
      ]}
    >
      {segment.label}
    </Text>
  ));
}

/** What a row needs for its tap target. */
interface PressableRow {
  id: string;
  testID?: string | undefined;
  disabled?: boolean | undefined;
  onPress?: (() => void) | undefined;
}

/**
 * The row's tap target: borderless, spoken as `label`, and disabled when
 * the row is disabled or has no action.
 */
export function RowButton({
  row,
  label,
  modifiers = [],
  children,
}: {
  row: PressableRow;
  label: string;
  modifiers?: RowSurface;
  children: React.ReactElement;
}): React.JSX.Element {
  return (
    <Button
      {...definedProps({ onPress: row.onPress })}
      testID={row.testID ?? row.id}
      modifiers={[
        buttonStyle("borderless"),
        disabled(row.disabled === true || !row.onPress),
        accessibilityLabel(label),
        ...modifiers,
      ]}
    >
      {children}
    </Button>
  );
}

/**
 * A symbol on a neutral rounded tile, or a small image filling it: the
 * identity of a workspace or app in a row (40 pt) or a hero header (72 pt).
 */
export function Tile({
  symbol,
  image,
  size,
  radius,
  fill,
  symbolSize,
}: {
  symbol?: NativeSymbol | undefined;
  image?: string | undefined;
  size: number;
  radius: number;
  fill: string;
  symbolSize: number;
}): React.JSX.Element | null {
  const { theme } = useTheme();
  const shape = shapes.roundedRectangle({
    cornerRadius: radius,
    roundedCornerStyle: "continuous",
  });
  if (image)
    return (
      <Image
        uiImage={image}
        modifiers={[
          resizable(),
          aspectRatio({ contentMode: "fill" }),
          frame({ width: size, height: size }),
          background(fill, shape),
          clipShape("roundedRectangle", radius),
        ]}
      />
    );
  if (!symbol) return null;
  return (
    <Image
      systemName={symbol}
      modifiers={[
        font({ size: symbolSize, weight: "medium" }),
        foregroundStyle(theme.text),
        frame({ width: size, height: size }),
        background(fill, shape),
      ]}
    />
  );
}

/** A plain glyph in a fixed column, ink unless a status colors it. */
export function LeadingSymbol({
  symbol,
  color,
}: {
  symbol: NativeSymbol;
  color?: string | undefined;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <Image
      systemName={symbol}
      modifiers={[
        font({ textStyle: "body" }),
        foregroundStyle(color ?? theme.text),
        frame({ width: 28 }),
      ]}
    />
  );
}

/** The small colored dot before a status line; the text names the status. */
function StatusDot({
  status,
}: {
  status: NativeFormStatus;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <Circle
      modifiers={[
        foregroundStyle(statusColor(status, theme)),
        frame({ width: 7, height: 7 }),
        accessibilityHidden(true),
      ]}
    />
  );
}

/** Secondary line led by a status dot, or by a small spinner while busy. */
export function StatusLine({
  text,
  tone,
  status,
  busy,
  centered,
}: StatusLineProps): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <HStack spacing={6}>
      {busy ? (
        <ProgressView modifiers={[controlSize("small")]} />
      ) : status ? (
        <StatusDot status={status} />
      ) : null}
      <Text
        modifiers={[
          font({ textStyle: "subheadline" }),
          foregroundStyle(toneColor(theme, tone)),
          lineLimit(centered ? 2 : 1),
          ...(centered ? [multilineTextAlignment("center")] : []),
        ]}
      >
        {text}
      </Text>
    </HStack>
  );
}

export function SwipeButtons({
  actions,
  onAction,
}: {
  actions: NativeFormSwipeAction[];
  onAction?: ((id: string) => void) | undefined;
}): React.JSX.Element {
  const { theme } = useTheme();
  const buttons = actions.map((action) => (
    <Button
      key={action.id}
      label={action.title}
      systemImage={action.symbol}
      {...definedProps({
        role: action.destructive ? ("destructive" as const) : undefined,
      })}
      onPress={() => onAction?.(action.id)}
      modifiers={
        action.destructive
          ? []
          : [
              tint(
                actionFill(
                  !action.tone || action.tone === "default"
                    ? "accent"
                    : action.tone,
                  theme,
                ),
              ),
            ]
      }
    />
  ));
  return <>{buttons}</>;
}

/**
 * A trailing capsule with its own tap target, as in the App Store: ink for
 * the action that changes state, a neutral fill otherwise.
 */
export function AccessoryButton({
  accessory,
  inactive,
}: AccessoryButtonProps): React.JSX.Element {
  const { theme } = useTheme();
  const label = accessoryLabel(accessory);
  if (accessory.busy)
    return (
      <ProgressView
        {...definedProps({ testID: accessory.testID })}
        modifiers={[accessibilityLabel(label)]}
      />
    );
  const off = inactive === true || accessory.disabled === true;
  const fill = off
    ? theme.controlFill
    : accessory.prominent
      ? theme.primary
      : theme.controlFill;
  const color = off
    ? theme.subtleText
    : accessory.prominent
      ? theme.primaryForeground
      : theme.text;
  return (
    <Button
      onPress={accessory.onPress}
      {...definedProps({ testID: accessory.testID })}
      modifiers={[
        buttonStyle("borderless"),
        disabled(off),
        accessibilityLabel(label),
      ]}
    >
      <Text
        modifiers={[
          font({ textStyle: "subheadline", weight: "semibold" }),
          foregroundStyle(color),
          lineLimit(1),
          padding({ horizontal: 14, vertical: 6 }),
          background(fill, shapes.capsule()),
          // The capsule stays compact; the 44 pt frame around it is the target.
          frame({ minHeight: 44 }),
          contentShape(shapes.rectangle()),
        ]}
      >
        {accessory.title}
      </Text>
    </Button>
  );
}
