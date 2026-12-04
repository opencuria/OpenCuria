/** Material rendering of one `NativeForm` row by kind. */
import React from "react";
import {
  Box,
  Column,
  FilledTonalIconButton,
  Icon,
  LinearProgressIndicator,
  ListItem,
  Row,
  Switch,
  Text,
} from "@expo/ui/jetpack-compose";
import {
  clickable,
  fillMaxWidth,
  padding,
  semantics,
  testID as composeTestID,
} from "@expo/ui/jetpack-compose/modifiers";
import { androidIcon } from "../androidIcons";
import type { NativeFormRow } from "../NativeForm.types";
import { SegmentedChoiceRow } from "../SegmentedChoiceRow.android";
import { statusColor } from "../statusColors";
import { useTheme } from "../theme";
import { spokenLabel, toneColor, unitProgress } from "./shared";

import { LeadingIcon, Spinner, rowColors, switchColors } from "./parts.android";
import { HeaderRow, ItemRow } from "./ItemRow.android";
import {
  DateRow,
  NavigationRow,
  PickerRow,
  TextRow,
  WeekdaysRow,
} from "./fieldRows.android";
import { CardRow, LinkRow, ProfileRow } from "./contentRows.android";

/** A grouped row; hero and profile rows render in `FormSection` instead. */
export function FormRow({
  row,
}: {
  row: NativeFormRow;
}): React.JSX.Element | null {
  const { theme } = useTheme();
  switch (row.kind) {
    case "item":
      return <ItemRow row={row} />;
    case "header":
      return <HeaderRow row={row} top={8} />;
    case "link":
      return <LinkRow row={row} />;
    case "profile":
      return <ProfileRow row={row} top={8} />;
    case "card":
      return <CardRow row={row} />;
    case "text":
      return <TextRow row={row} />;
    case "picker":
      return <PickerRow row={row} />;
    case "toggle":
      return (
        <ListItem
          colors={rowColors(theme)}
          modifiers={[
            fillMaxWidth(),
            composeTestID(row.testID ?? row.id),
            semantics({
              contentDescription: spokenLabel(row.label, row.subtitle),
            }),
            ...(row.disabled
              ? []
              : [
                  clickable(() => {
                    row.onChange(!row.value);
                  }),
                ]),
          ]}
        >
          {row.symbol ? (
            <ListItem.LeadingContent>
              <LeadingIcon symbol={row.symbol} />
            </ListItem.LeadingContent>
          ) : null}
          <ListItem.HeadlineContent>
            <Text
              color={row.disabled ? theme.subtleText : theme.text}
              style={{ typography: "bodyLarge" }}
            >
              {row.label}
            </Text>
          </ListItem.HeadlineContent>
          {row.subtitle ? (
            <ListItem.SupportingContent>
              <Text
                color={toneColor(theme, row.subtitleTone)}
                style={{ typography: "bodyMedium" }}
              >
                {row.subtitle}
              </Text>
            </ListItem.SupportingContent>
          ) : null}
          <ListItem.TrailingContent>
            <Switch
              value={row.value}
              enabled={!row.disabled}
              onCheckedChange={row.onChange}
              colors={switchColors(theme)}
            />
          </ListItem.TrailingContent>
        </ListItem>
      );
    case "stepper": {
      const stepColors = {
        containerColor: theme.controlFill,
        contentColor: theme.text,
        disabledContainerColor: theme.controlFill,
        disabledContentColor: theme.subtleText,
      };
      return (
        <ListItem
          colors={rowColors(theme)}
          modifiers={[
            fillMaxWidth(),
            composeTestID(row.testID ?? row.id),
            semantics({
              contentDescription: `${row.label}, ${row.format(row.value)}`,
            }),
          ]}
        >
          <ListItem.HeadlineContent>
            <Text
              color={row.disabled ? theme.subtleText : theme.text}
              style={{ typography: "bodyLarge" }}
            >
              {row.label}
            </Text>
          </ListItem.HeadlineContent>
          <ListItem.SupportingContent>
            <Text color={theme.mutedText} style={{ typography: "bodyMedium" }}>
              {row.format(row.value)}
            </Text>
          </ListItem.SupportingContent>
          <ListItem.TrailingContent>
            <Row
              verticalAlignment="center"
              horizontalArrangement={{ spacedBy: 8 }}
            >
              <FilledTonalIconButton
                enabled={!row.disabled && row.value > row.min}
                colors={stepColors}
                onClick={() => {
                  row.onChange(Math.max(row.min, row.value - row.step));
                }}
                modifiers={[
                  semantics({ contentDescription: `Decrease ${row.label}` }),
                ]}
              >
                <Icon source={androidIcon("minus")!} size={20} />
              </FilledTonalIconButton>
              <FilledTonalIconButton
                enabled={!row.disabled && row.value < row.max}
                colors={stepColors}
                onClick={() => {
                  row.onChange(Math.min(row.max, row.value + row.step));
                }}
                modifiers={[
                  semantics({ contentDescription: `Increase ${row.label}` }),
                ]}
              >
                <Icon source={androidIcon("plus")!} size={20} />
              </FilledTonalIconButton>
            </Row>
          </ListItem.TrailingContent>
        </ListItem>
      );
    }
    case "segmented":
      return (
        <Box modifiers={[fillMaxWidth(), padding(16, 10, 16, 10)]}>
          <SegmentedChoiceRow
            label={row.label}
            value={row.value}
            options={row.options}
            onChange={row.onChange}
            disabled={row.disabled}
            testID={row.testID ?? row.id}
          />
        </Box>
      );
    case "weekdays":
      return <WeekdaysRow row={row} />;
    case "date":
      return <DateRow row={row} />;
    case "value":
      if (row.onPress)
        return <NavigationRow row={{ ...row, onPress: row.onPress }} />;
      if (row.monospace || row.stacked)
        return (
          <ListItem
            colors={rowColors(theme)}
            modifiers={[
              fillMaxWidth(),
              composeTestID(row.testID ?? row.id),
              semantics({ contentDescription: `${row.label}, ${row.value}` }),
            ]}
          >
            {row.symbol ? (
              <ListItem.LeadingContent>
                <LeadingIcon symbol={row.symbol} />
              </ListItem.LeadingContent>
            ) : null}
            <ListItem.HeadlineContent>
              <Text color={theme.text} style={{ typography: "bodyLarge" }}>
                {row.label}
              </Text>
            </ListItem.HeadlineContent>
            <ListItem.SupportingContent>
              <Text
                color={toneColor(
                  theme,
                  row.tone ?? (row.monospace ? "default" : "muted"),
                )}
                style={{
                  typography: "bodyMedium",
                  ...(row.monospace ? { fontFamily: "monospace" } : {}),
                }}
              >
                {row.value}
              </Text>
            </ListItem.SupportingContent>
          </ListItem>
        );
      return (
        <ListItem
          colors={rowColors(theme)}
          modifiers={[fillMaxWidth(), composeTestID(row.testID ?? row.id)]}
        >
          {row.symbol ? (
            <ListItem.LeadingContent>
              <LeadingIcon symbol={row.symbol} />
            </ListItem.LeadingContent>
          ) : null}
          <ListItem.HeadlineContent>
            <Text color={theme.text} style={{ typography: "bodyLarge" }}>
              {row.label}
            </Text>
          </ListItem.HeadlineContent>
          <ListItem.TrailingContent>
            <Text
              color={toneColor(theme, row.tone)}
              maxLines={2}
              style={{ typography: "bodyMedium" }}
            >
              {row.value}
            </Text>
          </ListItem.TrailingContent>
        </ListItem>
      );
    case "gauge":
      return (
        <ListItem
          colors={rowColors(theme)}
          modifiers={[
            fillMaxWidth(),
            semantics({
              contentDescription: `${row.label}, ${row.valueLabel}`,
            }),
          ]}
        >
          <ListItem.HeadlineContent>
            <Text color={theme.text} style={{ typography: "bodyLarge" }}>
              {row.label}
            </Text>
          </ListItem.HeadlineContent>
          <ListItem.SupportingContent>
            <Column
              verticalArrangement={{ spacedBy: 6 }}
              modifiers={[padding(0, 6, 0, 0)]}
            >
              <LinearProgressIndicator
                progress={unitProgress(row.value)}
                color={
                  row.tone === "danger"
                    ? statusColor("critical", theme)
                    : row.tone === "warning"
                      ? statusColor("attention", theme)
                      : theme.primary
                }
                trackColor={theme.controlFill}
                modifiers={[fillMaxWidth()]}
              />
              <Text
                color={toneColor(
                  theme,
                  row.tone === "default" ? "muted" : row.tone,
                )}
                style={{ typography: "bodyMedium" }}
              >
                {row.valueLabel}
              </Text>
            </Column>
          </ListItem.SupportingContent>
        </ListItem>
      );
    case "button": {
      const color = row.disabled
        ? theme.subtleText
        : row.destructive
          ? theme.danger
          : theme.text;
      const icon = androidIcon(row.symbol);
      return (
        <ListItem
          colors={rowColors(theme)}
          modifiers={[
            fillMaxWidth(),
            composeTestID(row.testID ?? row.id),
            semantics({ contentDescription: row.title }),
            ...(row.disabled || row.busy ? [] : [clickable(row.onPress)]),
          ]}
        >
          {icon ? (
            <ListItem.LeadingContent>
              <Icon source={icon} tint={color} size={22} />
            </ListItem.LeadingContent>
          ) : null}
          <ListItem.HeadlineContent>
            <Text
              color={color}
              style={{ typography: "bodyLarge", fontWeight: "500" }}
            >
              {row.title}
            </Text>
          </ListItem.HeadlineContent>
          {row.busy ? (
            <ListItem.TrailingContent>
              <Spinner />
            </ListItem.TrailingContent>
          ) : null}
        </ListItem>
      );
    }
    case "note": {
      const color = toneColor(theme, row.tone);
      const icon = row.busy ? null : androidIcon(row.symbol);
      return (
        <Row
          verticalAlignment={row.busy ? "center" : "top"}
          horizontalArrangement={{ spacedBy: 10 }}
          modifiers={[fillMaxWidth(), padding(16, 14, 16, 14)]}
        >
          {row.busy ? (
            <Spinner edge={16} />
          ) : icon ? (
            <Icon source={icon} tint={color} size={16} />
          ) : null}
          <Text color={color} style={{ typography: "bodySmall" }}>
            {row.text}
          </Text>
        </Row>
      );
    }
  }
}
