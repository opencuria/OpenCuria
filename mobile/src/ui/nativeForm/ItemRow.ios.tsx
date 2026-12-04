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

export function ItemRow({
  row,
  surface,
}: {
  row: NativeFormItemRow;
  surface: RowSurface;
}): React.JSX.Element {
  const { theme } = useTheme();
  const label = itemRowLabel(row);
  const leadingColor = toneColor(theme, row.leadingTone ?? "default");
  // [busy] [badge] [accessory] [✓] [ⓘ]: without an accessory the checkmark
  // stays inside the row's button, so it is part of the tap target.
  const checkmark = row.selected ? (
    <Image
      systemName="checkmark"
      modifiers={[
        font({ textStyle: "body", weight: "semibold" }),
        foregroundStyle(theme.text),
        // The row's button announces the selection.
        accessibilityHidden(true),
      ]}
    />
  ) : null;
  const content = (
    // The label fills the row so its whole width and height is the target.
    <HStack
      spacing={12}
      modifiers={[
        frame({ maxWidth: Infinity, alignment: "leading", minHeight: 44 }),
        contentShape(shapes.rectangle()),
      ]}
    >
      {row.leadingText ? (
        // Tabular figures in a minimum width keep an agenda's times aligned;
        // larger Dynamic Type sizes may widen the column.
        <HStack
          alignment="firstTextBaseline"
          spacing={2}
          modifiers={[
            frame({
              minWidth: row.leadingCaption ? 84 : 62,
              alignment: "leading",
            }),
          ]}
        >
          <Text
            modifiers={[
              font({ textStyle: "title3", weight: "semibold" }),
              monospacedDigit(),
              foregroundStyle(leadingColor),
              lineLimit(1),
            ]}
          >
            {row.leadingText}
          </Text>
          {row.leadingCaption ? (
            <Text
              modifiers={[
                font({ textStyle: "caption", weight: "semibold" }),
                foregroundStyle(leadingColor),
                lineLimit(1),
              ]}
            >
              {row.leadingCaption}
            </Text>
          ) : null}
        </HStack>
      ) : row.image || (row.symbol && row.tile) ? (
        <Tile
          symbol={row.symbol}
          image={row.image}
          size={40}
          radius={10}
          fill={theme.controlFill}
          symbolSize={18}
        />
      ) : row.symbol ? (
        <LeadingSymbol
          symbol={row.symbol}
          color={
            row.symbolStatus ? statusColor(row.symbolStatus, theme) : undefined
          }
        />
      ) : null}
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
      {row.badge && !row.accessory ? (
        <Text
          modifiers={[
            font({ textStyle: "caption", weight: "semibold" }),
            foregroundStyle(theme.text),
            lineLimit(1),
            padding({ horizontal: 8, vertical: 3 }),
            background(theme.controlFill, shapes.capsule()),
          ]}
        >
          {row.badge}
        </Text>
      ) : null}
      {row.accessory ? null : checkmark}
    </HStack>
  );
  const swipes = Boolean(row.leadingSwipe?.length || row.trailingSwipe?.length);
  const menus = Boolean(row.actions?.length);
  // Only the outermost view carries the row background, so List reads it.
  const body = (
    <HStack spacing={8} modifiers={swipes || menus ? [] : surface}>
      <Button
        onPress={row.onPress}
        testID={row.testID ?? row.id}
        modifiers={[
          buttonStyle("borderless"),
          disabled(Boolean(row.disabled || !row.onPress)),
          accessibilityLabel(label),
          accessibilityAddTraits(row.selected ? ["isSelected"] : []),
        ]}
      >
        {content}
      </Button>
      {row.accessory ? (
        <>
          <AccessoryButton accessory={row.accessory} inactive={row.disabled} />
          {checkmark}
        </>
      ) : null}
      {row.onInfo ? (
        <Button
          onPress={row.onInfo}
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
      ) : null}
    </HStack>
  );
  const menu = row.actions?.length ? (
    <ContextMenu modifiers={swipes ? [] : surface}>
      <ContextMenu.Trigger>{body}</ContextMenu.Trigger>
      <ContextMenu.Items>
        {row.actions.map((action) => (
          <Button
            key={action.id}
            label={action.title}
            systemImage={
              action.symbol as React.ComponentProps<
                typeof Button
              >["systemImage"]
            }
            role={action.destructive ? "destructive" : undefined}
            modifiers={[disabled(Boolean(action.disabled))]}
            onPress={() => row.onAction?.(action.id)}
          />
        ))}
      </ContextMenu.Items>
    </ContextMenu>
  ) : (
    body
  );
  if (!swipes) return menu;
  return (
    <SwipeActions modifiers={surface}>
      {menu}
      {row.leadingSwipe?.length ? (
        <SwipeActions.Actions edge="leading">
          {SwipeButtons({ actions: row.leadingSwipe, onAction: row.onAction })}
        </SwipeActions.Actions>
      ) : null}
      {row.trailingSwipe?.length ? (
        <SwipeActions.Actions edge="trailing" allowsFullSwipe={false}>
          {SwipeButtons({
            actions: row.trailingSwipe,
            onAction: row.onAction,
          })}
        </SwipeActions.Actions>
      ) : null}
    </SwipeActions>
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
            {row.actions.map((action) => {
              const color = action.disabled
                ? theme.subtleText
                : action.destructive
                  ? theme.danger
                  : theme.text;
              return (
                <Button
                  key={action.id}
                  onPress={() => {
                    row.onAction(action.id);
                  }}
                  testID={`${row.id}-${action.id}`}
                  role={action.destructive ? "destructive" : undefined}
                  modifiers={[
                    buttonStyle(QUICK_ACTION_STYLE),
                    tint(theme.text),
                    disabled(Boolean(action.disabled)),
                    accessibilityLabel(action.title),
                  ]}
                >
                  <VStack
                    spacing={4}
                    modifiers={[frame({ width: 64, height: 46 })]}
                  >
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
                        foregroundStyle(
                          action.disabled ? theme.subtleText : theme.text,
                        ),
                        lineLimit(1),
                        minimumScaleFactor(0.8),
                      ]}
                    >
                      {action.title}
                    </Text>
                  </VStack>
                </Button>
              );
            })}
          </HStack>
        </GlassEffectContainer>
      ) : null}
    </VStack>
  );
}
