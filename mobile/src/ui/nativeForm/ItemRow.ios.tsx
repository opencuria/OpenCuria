/** SwiftUI item rows and hero headers of `NativeForm`. */
import React from "react";
import {
  Button,
  ContextMenu,
  GlassEffectContainer,
  HStack,
  Image,
  ProgressView,
  Spacer,
  SwipeActions,
  Text,
  VStack,
} from "@expo/ui/swift-ui";
import {
  accessibilityAddTraits,
  accessibilityHidden,
  accessibilityLabel,
  background,
  buttonStyle,
  contentShape,
  disabled,
  font,
  foregroundStyle,
  frame,
  lineLimit,
  listRowBackground,
  listRowInsets,
  minimumScaleFactor,
  monospacedDigit,
  multilineTextAlignment,
  padding,
  shapes,
  tint,
} from "@expo/ui/swift-ui/modifiers";
import type {
  NativeFormHeaderRow,
  NativeFormItemRow,
  NativeFormQuickAction,
} from "../NativeForm.types";
import { statusColor } from "../statusColors";
import { useTheme } from "../theme";
import { itemRowLabel, toneColor } from "./shared";
import {
  AccessoryButton,
  CLEAR,
  LeadingSymbol,
  QUICK_ACTION_STYLE,
  RowSurface,
  StatusLine,
  SwipeButtons,
  Tile,
} from "./parts.ios";
import { MenuActionButton } from "../MenuActionButton.ios";
import { definedProps } from "../definedProps";

/** Leading times, a tile or image, or a plain symbol. */
function ItemLeading({
  row,
}: {
  row: NativeFormItemRow;
}): React.JSX.Element | null {
  const { theme } = useTheme();
  if (row.leadingText) return <LeadingTimes row={row} text={row.leadingText} />;
  if (row.image || (row.symbol && row.tile))
    return (
      <Tile
        symbol={row.symbol}
        image={row.image}
        size={40}
        radius={10}
        fill={theme.controlFill}
        symbolSize={18}
      />
    );
  if (!row.symbol) return null;
  return (
    <LeadingSymbol
      symbol={row.symbol}
      color={
        row.symbolStatus ? statusColor(row.symbolStatus, theme) : undefined
      }
    />
  );
}

/**
 * Tabular figures in a minimum width keep an agenda's times aligned; larger
 * Dynamic Type sizes may widen the column.
 */
function LeadingTimes({
  row,
  text,
}: {
  row: NativeFormItemRow;
  text: string;
}): React.JSX.Element {
  const { theme } = useTheme();
  const color = toneColor(theme, row.leadingTone ?? "default");
  return (
    <HStack
      alignment="firstTextBaseline"
      spacing={2}
      modifiers={[
        frame({ minWidth: row.leadingCaption ? 84 : 62, alignment: "leading" }),
      ]}
    >
      <Text
        modifiers={[
          font({ textStyle: "title3", weight: "semibold" }),
          monospacedDigit(),
          foregroundStyle(color),
          lineLimit(1),
        ]}
      >
        {text}
      </Text>
      {row.leadingCaption ? (
        <Text
          modifiers={[
            font({ textStyle: "caption", weight: "semibold" }),
            foregroundStyle(color),
            lineLimit(1),
          ]}
        >
          {row.leadingCaption}
        </Text>
      ) : null}
    </HStack>
  );
}

function Checkmark(): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <Image
      systemName="checkmark"
      modifiers={[
        font({ textStyle: "body", weight: "semibold" }),
        foregroundStyle(theme.text),
        // The row's button announces the selection.
        accessibilityHidden(true),
      ]}
    />
  );
}

function Badge({ text }: { text: string }): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <Text
      modifiers={[
        font({ textStyle: "caption", weight: "semibold" }),
        foregroundStyle(theme.text),
        lineLimit(1),
        padding({ horizontal: 8, vertical: 3 }),
        background(theme.controlFill, shapes.capsule()),
      ]}
    >
      {text}
    </Text>
  );
}

/**
 * [busy] [badge] [accessory] [✓] [ⓘ]: without an accessory the checkmark
 * stays inside the row's button, so it is part of the tap target. The label
 * fills the row so its whole width and height is the target.
 */
function ItemContent({ row }: { row: NativeFormItemRow }): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <HStack
      spacing={12}
      modifiers={[
        frame({ maxWidth: Infinity, alignment: "leading", minHeight: 44 }),
        contentShape(shapes.rectangle()),
      ]}
    >
      <ItemLeading row={row} />
      <VStack alignment="leading" spacing={2}>
        <Text
          modifiers={[
            font({
              textStyle: "body",
              weight: row.selected ? "semibold" : "regular",
            }),
            foregroundStyle(theme.text),
            lineLimit(1),
          ]}
        >
          {row.title}
        </Text>
        {row.subtitle ? (
          <StatusLine
            text={row.subtitle}
            tone={row.subtitleTone}
            status={row.status}
          />
        ) : null}
      </VStack>
      <Spacer />
      {row.busy ? <ProgressView /> : null}
      {row.badge && !row.accessory ? <Badge text={row.badge} /> : null}
      {row.selected && !row.accessory ? <Checkmark /> : null}
    </HStack>
  );
}

function InfoButton({
  row,
  onInfo,
}: {
  row: NativeFormItemRow;
  onInfo: () => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <Button
      onPress={onInfo}
      modifiers={[
        buttonStyle("borderless"),
        accessibilityLabel(row.infoLabel ?? `Details for ${row.title}`),
      ]}
    >
      <Image
        systemName="info.circle"
        size={20}
        color={theme.text}
        // The glyph stays 20 pt at the trailing edge; the 44 pt frame
        // around it is the target.
        modifiers={[
          frame({ minWidth: 44, minHeight: 44, alignment: "trailing" }),
          contentShape(shapes.rectangle()),
        ]}
      />
    </Button>
  );
}

/** The row's button with its trailing accessory and info buttons. */
function ItemBody({
  row,
  modifiers,
}: {
  row: NativeFormItemRow;
  modifiers: RowSurface;
}): React.JSX.Element {
  return (
    <HStack spacing={8} modifiers={modifiers}>
      <Button
        {...definedProps({ onPress: row.onPress })}
        testID={row.testID ?? row.id}
        modifiers={[
          buttonStyle("borderless"),
          disabled(row.disabled === true || !row.onPress),
          accessibilityLabel(itemRowLabel(row)),
          accessibilityAddTraits(row.selected ? ["isSelected"] : []),
        ]}
      >
        <ItemContent row={row} />
      </Button>
      {row.accessory ? (
        <>
          <AccessoryButton accessory={row.accessory} inactive={row.disabled} />
          {row.selected ? <Checkmark /> : null}
        </>
      ) : null}
      {row.onInfo ? <InfoButton row={row} onInfo={row.onInfo} /> : null}
    </HStack>
  );
}

/** The row, inside a context menu when it has actions. */
function ItemWithMenu({
  row,
  surface,
}: {
  row: NativeFormItemRow;
  surface: RowSurface;
}): React.JSX.Element {
  const actions = row.actions ?? [];
  // Only the outermost view carries the row background, so List reads it.
  if (!actions.length) return <ItemBody row={row} modifiers={surface} />;
  return (
    <ContextMenu modifiers={surface}>
      <ContextMenu.Trigger>
        <ItemBody row={row} modifiers={[]} />
      </ContextMenu.Trigger>
      <ContextMenu.Items>
        {actions.map((action) => (
          <MenuActionButton
            key={action.id}
            action={action}
            onSelect={(id) => row.onAction?.(id)}
          />
        ))}
      </ContextMenu.Items>
    </ContextMenu>
  );
}

export function ItemRow({
  row,
  surface,
}: {
  row: NativeFormItemRow;
  surface: RowSurface;
}): React.JSX.Element {
  const leading = row.leadingSwipe ?? [];
  const trailing = row.trailingSwipe ?? [];
  if (!leading.length && !trailing.length)
    return <ItemWithMenu row={row} surface={surface} />;
  return (
    <SwipeActions modifiers={surface}>
      <ItemWithMenu row={row} surface={[]} />
      {leading.length ? (
        <SwipeActions.Actions edge="leading">
          <SwipeButtons actions={leading} onAction={row.onAction} />
        </SwipeActions.Actions>
      ) : null}
      {trailing.length ? (
        <SwipeActions.Actions edge="trailing" allowsFullSwipe={false}>
          <SwipeButtons actions={trailing} onAction={row.onAction} />
        </SwipeActions.Actions>
      ) : null}
    </SwipeActions>
  );
}

function QuickActionButton({
  row,
  action,
}: {
  row: NativeFormHeaderRow;
  action: NativeFormQuickAction;
}): React.JSX.Element {
  const { theme } = useTheme();
  const color = action.disabled
    ? theme.subtleText
    : action.destructive
      ? theme.danger
      : theme.text;
  return (
    <Button
      onPress={() => {
        row.onAction(action.id);
      }}
      testID={`${row.id}-${action.id}`}
      {...definedProps({
        role: action.destructive ? ("destructive" as const) : undefined,
      })}
      modifiers={[
        buttonStyle(QUICK_ACTION_STYLE),
        tint(theme.text),
        disabled(Boolean(action.disabled)),
        accessibilityLabel(action.title),
      ]}
    >
      <VStack spacing={4} modifiers={[frame({ width: 64, height: 46 })]}>
        <Image
          systemName={action.symbol}
          modifiers={[
            font({ size: 19, weight: "medium" }),
            foregroundStyle(color),
          ]}
        />
        <Text
          modifiers={[
            font({ textStyle: "caption", weight: "medium" }),
            foregroundStyle(action.disabled ? theme.subtleText : theme.text),
            lineLimit(1),
            minimumScaleFactor(0.8),
          ]}
        >
          {action.title}
        </Text>
      </VStack>
    </Button>
  );
}

/** Hero header on the canvas with liquid-glass quick actions, as in Contacts. */
export function HeaderRow({
  row,
}: {
  row: NativeFormHeaderRow;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <VStack
      spacing={14}
      modifiers={[
        frame({ maxWidth: Infinity }),
        listRowBackground(CLEAR),
        listRowInsets({ top: 4, leading: 0, bottom: 4, trailing: 0 }),
      ]}
    >
      <Tile
        symbol={row.symbol}
        image={row.image}
        size={72}
        radius={18}
        fill={theme.card}
        symbolSize={30}
      />
      <VStack spacing={4}>
        <Text
          modifiers={[
            font({ textStyle: "title2", weight: "bold" }),
            foregroundStyle(theme.text),
            lineLimit(2),
            multilineTextAlignment("center"),
          ]}
        >
          {row.title}
        </Text>
        {row.subtitle ? (
          <StatusLine
            text={row.subtitle}
            tone={row.subtitleTone}
            status={row.status}
            busy={row.busy}
            centered
          />
        ) : null}
      </VStack>
      {row.actions.length ? (
        <GlassEffectContainer spacing={10}>
          <HStack spacing={10}>
            {row.actions.map((action) => (
              <QuickActionButton key={action.id} row={row} action={action} />
            ))}
          </HStack>
        </GlassEffectContainer>
      ) : null}
    </VStack>
  );
}
