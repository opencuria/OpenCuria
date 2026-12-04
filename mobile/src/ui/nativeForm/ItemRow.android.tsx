/** Material list items and hero headers of `NativeForm`. */
import React, { useState } from "react";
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
import { WORKSPACE_ICON, androidIcon } from "../androidIcons";
import type {
  NativeFormHeaderRow,
  NativeFormItemRow,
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

export function ItemRow({
  row,
}: {
  row: NativeFormItemRow;
}): React.JSX.Element {
  const { theme } = useTheme();
  const [menuOpen, setMenuOpen] = useState(false);
  // Material has no swipe actions; their actions join the row's menu.
  const menu = [
    ...(row.leadingSwipe ?? []).filter(
      (action) => !row.actions?.some((entry) => entry.id === action.id),
    ),
    ...(row.actions ?? []),
    ...(row.trailingSwipe ?? []).filter(
      (action) => !row.actions?.some((entry) => entry.id === action.id),
    ),
  ].map((action) => ({
    id: action.id,
    title: action.title,
    icon: androidIcon(action.symbol),
    destructive: action.destructive,
    disabled: "disabled" in action ? action.disabled : undefined,
  }));
  // Icons only when every entry has one, so the labels stay aligned.
  const menuIcons = menu.every((action) => action.icon);
  const leadingColor = toneColor(theme, row.leadingTone ?? "default");
  const badge = row.badge && !row.accessory ? row.badge : undefined;
  // Material rows keep one trailing action; details join the menu.
  const info = row.onInfo && !menu.length ? row.onInfo : undefined;
  const trailing = Boolean(
    row.busy || badge || row.accessory || row.selected || info || menu.length,
  );
  return (
    <ListItem
      colors={rowColors(theme)}
      modifiers={[
        fillMaxWidth(),
        composeTestID(row.testID ?? row.id),
        semantics({
          contentDescription: itemRowLabel(row),
        }),
        ...(!row.disabled && (row.onPress || menu.length)
          ? [
              combinedClickable(
                definedProps({
                  onClick: row.onPress,
                  onLongClick: menu.length
                    ? () => {
                        setMenuOpen(true);
                      }
                    : undefined,
                }),
              ),
            ]
          : []),
      ]}
    >
      {row.leadingText ? (
        <ListItem.LeadingContent>
          {/* Roboto figures are tabular, so a column of times aligns. */}
          <Row
            verticalAlignment="bottom"
            horizontalArrangement={{ spacedBy: 3 }}
            modifiers={[
              defaultMinSize({ minWidth: row.leadingCaption ? 92 : 72 }),
            ]}
          >
            <Text
              color={leadingColor}
              maxLines={1}
              softWrap={false}
              style={{ typography: "titleLarge", fontWeight: "500" }}
            >
              {row.leadingText}
            </Text>
            {row.leadingCaption ? (
              <Text
                color={leadingColor}
                maxLines={1}
                softWrap={false}
                style={{ typography: "labelMedium", fontWeight: "600" }}
                modifiers={[padding(0, 0, 0, 3)]}
              >
                {row.leadingCaption}
              </Text>
            ) : null}
          </Row>
        </ListItem.LeadingContent>
      ) : row.image || (row.symbol && row.tile) ? (
        <ListItem.LeadingContent>
          <Tile
            symbol={row.symbol}
            image={row.image}
            edge={40}
            radius={12}
            fill={theme.controlFill}
            iconSize={22}
          />
        </ListItem.LeadingContent>
      ) : row.symbol ? (
        <ListItem.LeadingContent>
          <Icon
            source={androidIcon(row.symbol) ?? WORKSPACE_ICON}
            tint={
              row.symbolStatus
                ? statusColor(row.symbolStatus, theme)
                : theme.text
            }
            size={24}
          />
        </ListItem.LeadingContent>
      ) : null}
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
      {row.subtitle ? (
        <ListItem.SupportingContent>
          <StatusLine
            text={row.subtitle}
            tone={row.subtitleTone}
            status={row.status}
          />
        </ListItem.SupportingContent>
      ) : null}
      {trailing ? (
        <ListItem.TrailingContent>
          <Row
            verticalAlignment="center"
            horizontalArrangement={{ spacedBy: 4 }}
          >
            {row.busy ? <Spinner /> : null}
            {badge ? (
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
                {badge}
              </Text>
            ) : null}
            {row.accessory ? (
              <AccessoryButton
                accessory={row.accessory}
                inactive={row.disabled}
              />
            ) : null}
            {row.selected ? (
              <Icon
                source={androidIcon("checkmark")!}
                tint={theme.text}
                size={22}
              />
            ) : null}
            {info ? (
              <IconButton
                onClick={info}
                colors={{
                  contentColor: theme.text,
                  disabledContentColor: theme.subtleText,
                }}
                modifiers={[
                  semantics({
                    contentDescription:
                      row.infoLabel ?? `Details for ${row.title}`,
                  }),
                ]}
              >
                <Icon
                  source={androidIcon("info.circle")!}
                  tint={theme.text}
                  size={22}
                />
              </IconButton>
            ) : null}
            {menu.length ? (
              <DropdownMenu
                expanded={menuOpen}
                color={theme.raised}
                onDismissRequest={() => {
                  setMenuOpen(false);
                }}
              >
                <DropdownMenu.Trigger>
                  <IconButton
                    onClick={() => {
                      setMenuOpen(true);
                    }}
                    colors={{ contentColor: theme.text }}
                    modifiers={[
                      semantics({
                        contentDescription: `Actions for ${row.title}`,
                      }),
                    ]}
                  >
                    <Icon
                      source={androidIcon("ellipsis")!}
                      tint={theme.text}
                      size={24}
                    />
                  </IconButton>
                </DropdownMenu.Trigger>
                <DropdownMenu.Items>
                  {menu.map((action) => (
                    <DropdownMenuItem
                      key={action.id}
                      enabled={!action.disabled}
                      {...definedProps({
                        elementColors: menuItemColors(
                          theme,
                          action.destructive,
                        ),
                      })}
                      onClick={() => {
                        setMenuOpen(false);
                        row.onAction?.(action.id);
                      }}
                    >
                      {menuIcons && action.icon ? (
                        <DropdownMenuItem.LeadingIcon>
                          <Icon source={action.icon} size={20} />
                        </DropdownMenuItem.LeadingIcon>
                      ) : null}
                      <DropdownMenuItem.Text>
                        <Text style={{ typography: "labelLarge" }}>
                          {action.title}
                        </Text>
                      </DropdownMenuItem.Text>
                    </DropdownMenuItem>
                  ))}
                </DropdownMenu.Items>
              </DropdownMenu>
            ) : null}
          </Row>
        </ListItem.TrailingContent>
      ) : null}
    </ListItem>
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
          horizontalArrangement={{
            spacedBy: row.actions.length >= 5 ? 0 : 8,
          }}
          modifiers={[padding(0, 4, 0, 0)]}
        >
          {row.actions.map((action) => (
            <Column
              key={action.id}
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
                  tint={
                    action.disabled
                      ? theme.subtleText
                      : action.destructive
                        ? theme.danger
                        : theme.text
                  }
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
          ))}
        </Row>
      ) : null}
    </Column>
  );
}
