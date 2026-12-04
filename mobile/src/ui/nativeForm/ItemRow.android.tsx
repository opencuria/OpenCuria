/** Material list items and hero headers of `NativeForm`. */
import React, { useState } from "react";
import type { ImageSourcePropType } from "react-native";
import {
  Column,
  DropdownMenu,
  DropdownMenuItem,
  FilledTonalIconButton,
  Icon,
  IconButton,
  ListItem,
  Row,
  Text,
} from "@expo/ui/jetpack-compose";
import {
  background,
  clip,
  combinedClickable,
  defaultMinSize,
  fillMaxWidth,
  padding,
  semantics,
  size,
  testID as composeTestID,
  width,
} from "@expo/ui/jetpack-compose/modifiers";
import { androidIcon, bundledIcon, WORKSPACE_ICON } from "../androidIcons";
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
  CAPSULE,
  Spinner,
  StatusLine,
  Tile,
  menuItemColors,
  rowColors,
} from "./parts.android";
import { definedProps } from "../definedProps";

/** An entry of a row's Material menu. */
interface RowMenuEntry {
  id: string;
  title: string;
  icon: ImageSourcePropType | null;
  destructive: boolean | undefined;
  disabled: boolean | undefined;
}

/** Material has no swipe actions; their actions join the row's menu. */
function rowMenu(row: NativeFormItemRow): RowMenuEntry[] {
  const listed = (id: string) =>
    row.actions?.some((entry) => entry.id === id) ?? false;
  return [
    ...(row.leadingSwipe ?? []).filter((action) => !listed(action.id)),
    ...(row.actions ?? []),
    ...(row.trailingSwipe ?? []).filter((action) => !listed(action.id)),
  ].map((action) => ({
    id: action.id,
    title: action.title,
    icon: androidIcon(action.symbol),
    destructive: action.destructive,
    disabled: "disabled" in action ? action.disabled : undefined,
  }));
}

/** Roboto figures are tabular, so a column of times aligns. */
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
    <Row
      verticalAlignment="bottom"
      horizontalArrangement={{ spacedBy: 3 }}
      modifiers={[defaultMinSize({ minWidth: row.leadingCaption ? 92 : 72 })]}
    >
      <Text
        color={color}
        maxLines={1}
        softWrap={false}
        style={{ typography: "titleLarge", fontWeight: "500" }}
      >
        {text}
      </Text>
      {row.leadingCaption ? (
        <Text
          color={color}
          maxLines={1}
          softWrap={false}
          style={{ typography: "labelMedium", fontWeight: "600" }}
          modifiers={[padding(0, 0, 0, 3)]}
        >
          {row.leadingCaption}
        </Text>
      ) : null}
    </Row>
  );
}

function LeadingVisual({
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
        edge={40}
        radius={12}
        fill={theme.controlFill}
        iconSize={22}
      />
    );
  if (!row.symbol) return null;
  return (
    <Icon
      source={androidIcon(row.symbol) ?? WORKSPACE_ICON}
      tint={
        row.symbolStatus ? statusColor(row.symbolStatus, theme) : theme.text
      }
      size={24}
    />
  );
}

function Badge({ text }: { text: string }): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <Text
      color={theme.text}
      maxLines={1}
      style={{ typography: "labelMedium", fontWeight: "600" }}
      modifiers={[
        clip(CAPSULE),
        background(theme.controlFill),
        padding(8, 3, 8, 3),
      ]}
    >
      {text}
    </Text>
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
    <IconButton
      onClick={onInfo}
      colors={{
        contentColor: theme.text,
        disabledContentColor: theme.subtleText,
      }}
      modifiers={[
        semantics({
          contentDescription: row.infoLabel ?? `Details for ${row.title}`,
        }),
      ]}
    >
      <Icon source={bundledIcon("info.circle")} tint={theme.text} size={22} />
    </IconButton>
  );
}

function RowMenuItem({
  entry,
  showIcon,
  onSelect,
}: {
  entry: RowMenuEntry;
  showIcon: boolean;
  onSelect: (id: string) => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <DropdownMenuItem
      enabled={!entry.disabled}
      {...definedProps({
        elementColors: menuItemColors(theme, entry.destructive),
      })}
      onClick={() => {
        onSelect(entry.id);
      }}
    >
      {showIcon && entry.icon ? (
        <DropdownMenuItem.LeadingIcon>
          <Icon source={entry.icon} size={20} />
        </DropdownMenuItem.LeadingIcon>
      ) : null}
      <DropdownMenuItem.Text>
        <Text style={{ typography: "labelLarge" }}>{entry.title}</Text>
      </DropdownMenuItem.Text>
    </DropdownMenuItem>
  );
}

/** The row's overflow menu; a long press on the row opens it too. */
function RowMenu({
  row,
  menu,
  open,
  onOpenChange,
}: {
  row: NativeFormItemRow;
  menu: RowMenuEntry[];
  open: boolean;
  onOpenChange: (open: boolean) => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  // Icons only when every entry has one, so the labels stay aligned.
  const showIcons = menu.every((entry) => entry.icon);
  return (
    <DropdownMenu
      expanded={open}
      color={theme.raised}
      onDismissRequest={() => {
        onOpenChange(false);
      }}
    >
      <DropdownMenu.Trigger>
        <IconButton
          onClick={() => {
            onOpenChange(true);
          }}
          colors={{ contentColor: theme.text }}
          modifiers={[
            semantics({ contentDescription: `Actions for ${row.title}` }),
          ]}
        >
          <Icon source={bundledIcon("ellipsis")} tint={theme.text} size={24} />
        </IconButton>
      </DropdownMenu.Trigger>
      <DropdownMenu.Items>
        {menu.map((entry) => (
          <RowMenuItem
            key={entry.id}
            entry={entry}
            showIcon={showIcons}
            onSelect={(id) => {
              onOpenChange(false);
              row.onAction?.(id);
            }}
          />
        ))}
      </DropdownMenu.Items>
    </DropdownMenu>
  );
}

/** [busy] [badge] [accessory] [✓] [ⓘ] [menu] */
function TrailingControls({
  row,
  menu,
  menuOpen,
  onMenuOpenChange,
}: {
  row: NativeFormItemRow;
  menu: RowMenuEntry[];
  menuOpen: boolean;
  onMenuOpenChange: (open: boolean) => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  const badge = row.accessory ? undefined : row.badge;
  // Material rows keep one trailing action; details join the menu.
  const info = menu.length ? undefined : row.onInfo;
  return (
    <Row verticalAlignment="center" horizontalArrangement={{ spacedBy: 4 }}>
      {row.busy ? <Spinner /> : null}
      {badge ? <Badge text={badge} /> : null}
      {row.accessory ? (
        <AccessoryButton accessory={row.accessory} inactive={row.disabled} />
      ) : null}
      {row.selected ? (
        <Icon source={bundledIcon("checkmark")} tint={theme.text} size={22} />
      ) : null}
      {info ? <InfoButton row={row} onInfo={info} /> : null}
      {menu.length ? (
        <RowMenu
          row={row}
          menu={menu}
          open={menuOpen}
          onOpenChange={onMenuOpenChange}
        />
      ) : null}
    </Row>
  );
}

function hasTrailing(row: NativeFormItemRow, menu: RowMenuEntry[]): boolean {
  return [
    row.busy,
    !row.accessory && row.badge,
    row.accessory,
    row.selected,
    !menu.length && row.onInfo,
    menu.length,
  ].some(Boolean);
}

/** Tap runs the row; a long press opens its menu. */
function pressModifiers(
  row: NativeFormItemRow,
  menu: RowMenuEntry[],
  openMenu: () => void,
) {
  if (row.disabled || (!row.onPress && !menu.length)) return [];
  return [
    combinedClickable(
      definedProps({
        onClick: row.onPress,
        onLongClick: menu.length ? openMenu : undefined,
      }),
    ),
  ];
}

function ItemHeadline({ row }: { row: NativeFormItemRow }): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <ListItem.HeadlineContent>
      <Text
        color={row.disabled ? theme.subtleText : theme.text}
        maxLines={1}
        overflow="ellipsis"
        style={{
          typography: "bodyLarge",
          fontWeight: row.selected ? "600" : "400",
        }}
      >
        {row.title}
      </Text>
    </ListItem.HeadlineContent>
  );
}

export function ItemRow({
  row,
}: {
  row: NativeFormItemRow;
}): React.JSX.Element {
  const { theme } = useTheme();
  const [menuOpen, setMenuOpen] = useState(false);
  const menu = rowMenu(row);
  return (
    <ListItem
      colors={rowColors(theme)}
      modifiers={[
        fillMaxWidth(),
        composeTestID(row.testID ?? row.id),
        semantics({ contentDescription: itemRowLabel(row) }),
        ...pressModifiers(row, menu, () => {
          setMenuOpen(true);
        }),
      ]}
    >
      {row.leadingText || row.image || row.symbol ? (
        <ListItem.LeadingContent>
          <LeadingVisual row={row} />
        </ListItem.LeadingContent>
      ) : null}
      <ItemHeadline row={row} />
      {row.subtitle ? (
        <ListItem.SupportingContent>
          <StatusLine
            text={row.subtitle}
            tone={row.subtitleTone}
            status={row.status}
          />
        </ListItem.SupportingContent>
      ) : null}
      {hasTrailing(row, menu) ? (
        <ListItem.TrailingContent>
          <TrailingControls
            row={row}
            menu={menu}
            menuOpen={menuOpen}
            onMenuOpenChange={setMenuOpen}
          />
        </ListItem.TrailingContent>
      ) : null}
    </ListItem>
  );
}

function QuickAction({
  row,
  action,
}: {
  row: NativeFormHeaderRow;
  action: NativeFormQuickAction;
}): React.JSX.Element {
  const { theme } = useTheme();
  const tint = action.disabled
    ? theme.subtleText
    : action.destructive
      ? theme.danger
      : theme.text;
  return (
    <Column
      horizontalAlignment="center"
      verticalArrangement={{ spacedBy: 6 }}
      modifiers={[width(64)]}
    >
      <FilledTonalIconButton
        onClick={() => {
          row.onAction(action.id);
        }}
        enabled={!action.disabled}
        colors={{
          containerColor: theme.card,
          contentColor: theme.text,
          disabledContainerColor: theme.card,
          disabledContentColor: theme.subtleText,
        }}
        modifiers={[
          size(52, 52),
          composeTestID(`${row.id}-${action.id}`),
          semantics({ contentDescription: action.title }),
        ]}
      >
        <Icon
          source={androidIcon(action.symbol) ?? WORKSPACE_ICON}
          tint={tint}
          size={22}
        />
      </FilledTonalIconButton>
      <Text
        color={action.disabled ? theme.subtleText : theme.text}
        maxLines={1}
        overflow="ellipsis"
        style={{ typography: "labelMedium", textAlign: "center" }}
      >
        {action.title}
      </Text>
    </Column>
  );
}

/** Hero header on the canvas with tonal quick actions, as in Contacts. */
export function HeaderRow({
  row,
  top,
}: {
  row: NativeFormHeaderRow;
  top: number;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <Column
      horizontalAlignment="center"
      verticalArrangement={{ spacedBy: 12 }}
      modifiers={[fillMaxWidth(), padding(16, top, 16, 8)]}
    >
      <Tile
        symbol={row.symbol}
        image={row.image}
        edge={72}
        radius={20}
        fill={theme.card}
        iconSize={32}
      />
      <Column
        horizontalAlignment="center"
        verticalArrangement={{ spacedBy: 4 }}
      >
        <Text
          color={theme.text}
          maxLines={2}
          overflow="ellipsis"
          style={{
            typography: "headlineSmall",
            fontWeight: "600",
            textAlign: "center",
          }}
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
      </Column>
      {row.actions.length ? (
        // Fixed columns keep five actions on a 360 dp phone.
        <Row
          horizontalArrangement={{ spacedBy: row.actions.length >= 5 ? 0 : 8 }}
          modifiers={[padding(0, 4, 0, 0)]}
        >
          {row.actions.map((action) => (
            <QuickAction key={action.id} row={row} action={action} />
          ))}
        </Row>
      ) : null}
    </Column>
  );
}
