/** Material colors and small building blocks of `NativeForm` rows. */
import React from "react";
import {
  Box,
  Button,
  CircularProgressIndicator,
  Column,
  DropdownMenuItem,
  Icon,
  Image,
  ListItem,
  Row,
  Shape,
  Text,
} from "@expo/ui/jetpack-compose";
import {
  Shapes,
  background,
  clickable,
  clip,
  defaultMinSize,
  fillMaxWidth,
  padding,
  semantics,
  size,
  testID as composeTestID,
  type ModifierConfig,
} from "@expo/ui/jetpack-compose/modifiers";
import { WORKSPACE_ICON, androidIcon } from "../androidIcons";
import type { NativeFormStatus, NativeFormTone } from "../NativeForm.types";
import { statusColor } from "../statusColors";
import { useTheme, type OpenCuriaTheme } from "../theme";
import {
  accessoryLabel,
  toneColor,
  type AccessoryButtonProps,
  type StatusLineProps,
} from "./shared";

export const TRANSPARENT = "#00000000";

/** Outer corners of a segmented group and the small corners between its rows. */
export const OUTER_RADIUS = 20;
export const INNER_RADIUS = 4;

/** Capsule clip: Compose caps corner radii at half the height. */
export const CAPSULE = Shapes.RoundedCorner(100);

type MenuItemColors = React.ComponentProps<
  typeof DropdownMenuItem
>["elementColors"];

/** Ink list item colors on a segment; never the seeded palette. */
export function rowColors(theme: OpenCuriaTheme) {
  return {
    containerColor: TRANSPARENT,
    contentColor: theme.text,
    leadingContentColor: theme.text,
    trailingContentColor: theme.text,
    supportingContentColor: theme.mutedText,
    overlineContentColor: theme.mutedText,
  };
}

/** Ink menu entries; destructive ones in the danger color. */
export function menuItemColors(
  theme: OpenCuriaTheme,
  destructive?: boolean,
): MenuItemColors {
  const color = destructive ? theme.danger : theme.text;
  return {
    textColor: color,
    leadingIconColor: color,
    trailingIconColor: color,
    disabledTextColor: theme.subtleText,
    disabledLeadingIconColor: theme.subtleText,
    disabledTrailingIconColor: theme.subtleText,
  };
}

/** Switch in ink: a filled track when on, an outlined neutral one when off. */
export function switchColors(theme: OpenCuriaTheme) {
  return {
    checkedTrackColor: theme.primary,
    checkedThumbColor: theme.primaryForeground,
    checkedBorderColor: TRANSPARENT,
    checkedIconColor: theme.primary,
    uncheckedTrackColor: theme.controlFill,
    uncheckedThumbColor: theme.subtleText,
    uncheckedBorderColor: theme.subtleText,
    uncheckedIconColor: theme.controlFill,
    disabledCheckedTrackColor: theme.subtleText,
    disabledCheckedThumbColor: theme.card,
    disabledCheckedBorderColor: TRANSPARENT,
    disabledCheckedIconColor: theme.subtleText,
    disabledUncheckedTrackColor: theme.controlFill,
    disabledUncheckedThumbColor: theme.separator,
    disabledUncheckedBorderColor: theme.separator,
    disabledUncheckedIconColor: theme.controlFill,
  };
}

/** Monochrome date and time dialogs: ink selection on the menu surface. */
export function pickerColors(theme: OpenCuriaTheme) {
  return {
    containerColor: theme.raised,
    titleContentColor: theme.mutedText,
    headlineContentColor: theme.text,
    weekdayContentColor: theme.mutedText,
    subheadContentColor: theme.mutedText,
    navigationContentColor: theme.text,
    yearContentColor: theme.text,
    disabledYearContentColor: theme.subtleText,
    currentYearContentColor: theme.text,
    selectedYearContentColor: theme.primaryForeground,
    selectedYearContainerColor: theme.primary,
    dayContentColor: theme.text,
    disabledDayContentColor: theme.subtleText,
    selectedDayContentColor: theme.primaryForeground,
    selectedDayContainerColor: theme.primary,
    todayContentColor: theme.text,
    todayDateBorderColor: theme.text,
    dividerColor: theme.separator,
    clockDialColor: theme.controlFill,
    clockDialSelectedContentColor: theme.primaryForeground,
    clockDialUnselectedContentColor: theme.text,
    selectorColor: theme.primary,
    periodSelectorBorderColor: theme.separator,
    periodSelectorSelectedContainerColor: theme.primary,
    periodSelectorUnselectedContainerColor: TRANSPARENT,
    periodSelectorSelectedContentColor: theme.primaryForeground,
    periodSelectorUnselectedContentColor: theme.mutedText,
    timeSelectorSelectedContainerColor: theme.primary,
    timeSelectorSelectedContentColor: theme.primaryForeground,
    timeSelectorUnselectedContainerColor: theme.controlFill,
    timeSelectorUnselectedContentColor: theme.text,
  };
}

/** TalkBack name and test handle of a control, kept while it shows a spinner. */
export function controlSemantics(label: string, testID?: string) {
  return [
    ...(testID ? [composeTestID(testID)] : []),
    semantics({ contentDescription: label }),
  ];
}

/** A small indeterminate spinner, muted unless a color is given. */
export function Spinner({
  edge = 18,
  stroke = 2,
  color,
}: {
  edge?: number;
  stroke?: number;
  color?: string;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <CircularProgressIndicator
      color={color ?? theme.mutedText}
      trackColor={TRANSPARENT}
      strokeWidth={stroke}
      modifiers={[size(edge, edge)]}
    />
  );
}

/**
 * A symbol on a neutral rounded tile, or a small image filling it: the
 * identity of a workspace or app in a row (40 dp) or a hero header (72 dp).
 */
export function Tile({
  symbol,
  image,
  edge,
  radius,
  fill,
  iconSize,
}: {
  symbol?: string | undefined;
  image?: string | undefined;
  edge: number;
  radius: number;
  fill: string;
  iconSize: number;
}): React.JSX.Element {
  const { theme } = useTheme();
  const shape = Shapes.RoundedCorner(radius);
  if (image)
    return (
      <Image
        source={{ uri: image }}
        contentScale="crop"
        contentDescription={null}
        modifiers={[size(edge, edge), clip(shape), background(fill)]}
      />
    );
  return (
    <Box
      contentAlignment="center"
      modifiers={[size(edge, edge), clip(shape), background(fill)]}
    >
      <Icon
        source={androidIcon(symbol) ?? WORKSPACE_ICON}
        tint={theme.text}
        size={iconSize}
      />
    </Box>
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
    <Box
      modifiers={[
        size(7, 7),
        clip(Shapes.Circle),
        background(statusColor(status, theme)),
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
    <Row verticalAlignment="center" horizontalArrangement={{ spacedBy: 6 }}>
      {busy ? (
        <Spinner edge={14} />
      ) : status ? (
        <StatusDot status={status} />
      ) : null}
      <Text
        color={toneColor(theme, tone)}
        maxLines={centered ? 2 : 1}
        overflow="ellipsis"
        style={{
          typography: "bodyMedium",
          ...(centered ? { textAlign: "center" as const } : {}),
        }}
      >
        {text}
      </Text>
    </Row>
  );
}

/**
 * The centered column atop a page, e.g. a workspace's tile or the account's
 * initials above the title; `description` is what a screen reader says.
 */
export function HeroColumn({
  top,
  description,
  children,
}: {
  top: number;
  description?: string;
  children: React.ReactNode;
}): React.JSX.Element {
  return (
    <Column
      horizontalAlignment="center"
      verticalArrangement={{ spacedBy: 12 }}
      modifiers={[
        fillMaxWidth(),
        padding(16, top, 16, 8),
        ...(description
          ? [semantics({ contentDescription: description })]
          : []),
      ]}
    >
      {children}
    </Column>
  );
}

/** The large centered title of a hero column. */
export function HeroTitle({
  title,
  maxLines,
}: {
  title: string;
  maxLines: number;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <Text
      color={theme.text}
      maxLines={maxLines}
      overflow="ellipsis"
      style={{
        typography: "headlineSmall",
        fontWeight: "600",
        textAlign: "center",
      }}
    >
      {title}
    </Text>
  );
}

/**
 * A full-width list row: found by its test id, spoken as `description`, and
 * clickable when it has `onClick`.
 */
export function listRowModifiers(
  row: { id: string; testID?: string | undefined },
  description?: string,
  onClick?: (() => void) | null,
): ModifierConfig[] {
  return [
    fillMaxWidth(),
    composeTestID(row.testID ?? row.id),
    ...(description === undefined
      ? []
      : [semantics({ contentDescription: description })]),
    ...(onClick ? [clickable(onClick)] : []),
  ];
}

/** A row's leading icon and its label, quiet while the row is disabled. */
export function RowHeadline({
  label,
  symbol,
  inactive,
}: {
  label: string;
  symbol?: string | undefined;
  inactive?: boolean | undefined;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <>
      {symbol ? (
        <ListItem.LeadingContent>
          <LeadingIcon symbol={symbol} />
        </ListItem.LeadingContent>
      ) : null}
      <ListItem.HeadlineContent>
        <Text
          color={inactive ? theme.subtleText : theme.text}
          style={{ typography: "bodyLarge" }}
        >
          {label}
        </Text>
      </ListItem.HeadlineContent>
    </>
  );
}

/** A row's secondary text in the ink of its tone. */
export function RowSupportingText({
  text,
  tone,
}: {
  text: string;
  tone?: NativeFormTone | undefined;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <ListItem.SupportingContent>
      <Text color={toneColor(theme, tone)} style={{ typography: "bodyMedium" }}>
        {text}
      </Text>
    </ListItem.SupportingContent>
  );
}

/** A plain Material icon in ink, when one is bundled. */
export function LeadingIcon({
  symbol,
}: {
  symbol?: string;
}): React.JSX.Element | null {
  const { theme } = useTheme();
  const icon = androidIcon(symbol);
  return icon ? <Icon source={icon} tint={theme.text} size={24} /> : null;
}

/**
 * A trailing capsule with its own click target, as in Google Play: ink for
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
      <Box
        contentAlignment="center"
        modifiers={[
          defaultMinSize({ minWidth: 48, minHeight: 48 }),
          ...controlSemantics(label, accessory.testID),
        ]}
      >
        <Spinner edge={20} />
      </Box>
    );
  return (
    <Button
      onClick={accessory.onPress}
      enabled={!(inactive === true || accessory.disabled === true)}
      shape={Shape.Pill({})}
      colors={{
        containerColor: accessory.prominent ? theme.primary : theme.controlFill,
        contentColor: accessory.prominent
          ? theme.primaryForeground
          : theme.text,
        disabledContainerColor: theme.controlFill,
        disabledContentColor: theme.subtleText,
      }}
      contentPadding={{ start: 16, top: 6, end: 16, bottom: 6 }}
      modifiers={[
        defaultMinSize({ minHeight: 36 }),
        ...controlSemantics(label, accessory.testID),
      ]}
    >
      <Text
        maxLines={1}
        style={{ typography: "labelLarge", fontWeight: "600" }}
      >
        {accessory.title}
      </Text>
    </Button>
  );
}
