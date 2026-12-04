/** Material link, profile and card rows of `NativeForm`. */
import React, { useState } from "react";
import {
  Box,
  Button,
  Column,
  DropdownMenu,
  DropdownMenuItem,
  Icon,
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
  fillMaxWidth,
  padding,
  semantics,
  size,
  testID as composeTestID,
  weight,
} from "@expo/ui/jetpack-compose/modifiers";
import { androidIcon } from "../androidIcons";
import { useFormNavigation } from "../formNavigation";
import type {
  NativeFormCardRow,
  NativeFormLinkRow,
  NativeFormProfileRow,
} from "../NativeForm.types";
import { useTheme } from "../theme";
import { spokenLabel, toneColor } from "./shared";

import { Spinner, menuItemColors, rowColors } from "./parts.android";
import { definedProps } from "../definedProps";

/** Opens another settings page: icon, title, supporting text, value, chevron. */
export function LinkRow({
  row,
}: {
  row: NativeFormLinkRow;
}): React.JSX.Element {
  const { theme } = useTheme();
  const navigation = useFormNavigation();
  const icon = androidIcon(row.symbol);
  return (
    <ListItem
      colors={rowColors(theme)}
      modifiers={[
        fillMaxWidth(),
        composeTestID(row.testID ?? row.id),
        semantics({
          contentDescription: spokenLabel(row.title, row.subtitle, row.value),
        }),
        ...(row.disabled || !navigation
          ? []
          : [
              clickable(() => {
                navigation.push(row.route);
              }),
            ]),
      ]}
    >
      {icon ? (
        <ListItem.LeadingContent>
          <Icon source={icon} tint={theme.text} size={24} />
        </ListItem.LeadingContent>
      ) : null}
      <ListItem.HeadlineContent>
        <Text
          maxLines={1}
          overflow="ellipsis"
          color={row.disabled ? theme.subtleText : theme.text}
          style={{ typography: "bodyLarge" }}
        >
          {row.title}
        </Text>
      </ListItem.HeadlineContent>
      {row.subtitle ? (
        <ListItem.SupportingContent>
          <Text
            maxLines={1}
            overflow="ellipsis"
            color={toneColor(theme, row.subtitleTone)}
            style={{ typography: "bodyMedium" }}
          >
            {row.subtitle}
          </Text>
        </ListItem.SupportingContent>
      ) : null}
      <ListItem.TrailingContent>
        <Row verticalAlignment="center" horizontalArrangement={{ spacedBy: 4 }}>
          {row.busy ? <Spinner /> : null}
          {row.value ? (
            <Text
              color={toneColor(theme, row.valueTone)}
              maxLines={1}
              style={{ typography: "bodyMedium" }}
              modifiers={[padding(4, 0, 0, 0)]}
            >
              {row.value}
            </Text>
          ) : null}
          <Icon
            source={androidIcon("chevron.right")!}
            tint={theme.subtleText}
            size={24}
          />
        </Row>
      </ListItem.TrailingContent>
    </ListItem>
  );
}

/** The account's initials on a neutral circle and name, above the sections. */
export function ProfileRow({
  row,
  top,
}: {
  row: NativeFormProfileRow;
  top: number;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <Column
      horizontalAlignment="center"
      verticalArrangement={{ spacedBy: 12 }}
      modifiers={[
        fillMaxWidth(),
        padding(16, top, 16, 8),
        semantics({
          contentDescription: spokenLabel(row.title, row.subtitle),
        }),
      ]}
    >
      <Box
        contentAlignment="center"
        modifiers={[size(88, 88), clip(Shapes.Circle), background(theme.card)]}
      >
        <Text
          color={theme.text}
          maxLines={1}
          style={{ typography: "headlineLarge", fontWeight: "500" }}
        >
          {row.initials}
        </Text>
      </Box>
      <Column
        horizontalAlignment="center"
        verticalArrangement={{ spacedBy: 2 }}
      >
        <Text
          color={theme.text}
          maxLines={1}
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
          <Text
            color={theme.mutedText}
            maxLines={1}
            overflow="ellipsis"
            style={{ typography: "bodyMedium" }}
          >
            {row.subtitle}
          </Text>
        ) : null}
      </Column>
    </Column>
  );
}

/** A promoted card with an ink capsule action or menu. */
export function CardRow({
  row,
}: {
  row: NativeFormCardRow;
}): React.JSX.Element {
  const { theme } = useTheme();
  const [open, setOpen] = useState(false);
  const button = (
    <Button
      onClick={() => {
        if (row.onAction) row.onAction();
        else if (row.actions?.length) setOpen(true);
      }}
      enabled={!row.disabled}
      shape={Shape.Pill({})}
      colors={{
        containerColor: theme.primary,
        contentColor: theme.primaryForeground,
        disabledContainerColor: theme.controlFill,
        disabledContentColor: theme.subtleText,
      }}
      modifiers={[composeTestID(row.testID ?? row.id)]}
    >
      <Text style={{ typography: "labelLarge", fontWeight: "600" }}>
        {row.actionTitle}
      </Text>
    </Button>
  );
  return (
    <Row
      verticalAlignment="center"
      horizontalArrangement={{ spacedBy: 12 }}
      modifiers={[fillMaxWidth(), padding(16, 14, 16, 14)]}
    >
      <Column verticalArrangement={{ spacedBy: 2 }} modifiers={[weight(1)]}>
        <Text color={theme.text} style={{ typography: "titleMedium" }}>
          {row.title}
        </Text>
        {row.subtitle ? (
          <Text color={theme.mutedText} style={{ typography: "bodyMedium" }}>
            {row.subtitle}
          </Text>
        ) : null}
      </Column>
      {row.onAction || !row.actions?.length ? (
        button
      ) : (
        <DropdownMenu
          expanded={open}
          color={theme.raised}
          onDismissRequest={() => {
            setOpen(false);
          }}
        >
          <DropdownMenu.Trigger>{button}</DropdownMenu.Trigger>
          <DropdownMenu.Items>
            {row.actions.map((action) => (
              <DropdownMenuItem
                key={action.id}
                enabled={!action.disabled}
                {...definedProps({
                  elementColors: menuItemColors(theme, action.destructive),
                })}
                onClick={() => {
                  setOpen(false);
                  row.onSelect?.(action.id);
                }}
              >
                <DropdownMenuItem.Text>
                  <Text
                    style={{
                      typography: "labelLarge",
                      fontWeight: action.selected ? "600" : "400",
                    }}
                  >
                    {action.title}
                  </Text>
                </DropdownMenuItem.Text>
                {action.selected ? (
                  <DropdownMenuItem.TrailingIcon>
                    <Icon source={androidIcon("checkmark")!} size={20} />
                  </DropdownMenuItem.TrailingIcon>
                ) : null}
              </DropdownMenuItem>
            ))}
          </DropdownMenu.Items>
        </DropdownMenu>
      )}
    </Row>
  );
}
