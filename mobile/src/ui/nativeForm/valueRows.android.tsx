/** Material rows that show a value or an action: value, gauge, button, note. */
import React from "react";
import {
  Column,
  Icon,
  LinearProgressIndicator,
  ListItem,
  Row,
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
import type {
  NativeFormButtonRow,
  NativeFormGaugeRow,
  NativeFormNoteRow,
  NativeFormValueRow,
} from "../NativeForm.types";
import { useTheme } from "../theme";
import { buttonRowColor, gaugeColor, toneColor, unitProgress } from "./shared";
import { LeadingIcon, Spinner, rowColors } from "./parts.android";
import { NavigationRow } from "./fieldRows.android";

function ValueLabel({ row }: { row: NativeFormValueRow }): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <>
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
    </>
  );
}

/** Long or code-like values sit below their label. */
function StackedValueRow({
  row,
}: {
  row: NativeFormValueRow;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <ListItem
      colors={rowColors(theme)}
      modifiers={[
        fillMaxWidth(),
        composeTestID(row.testID ?? row.id),
        semantics({ contentDescription: `${row.label}, ${row.value}` }),
      ]}
    >
      <ValueLabel row={row} />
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
}

export function ValueRow({
  row,
}: {
  row: NativeFormValueRow;
}): React.JSX.Element {
  const { theme } = useTheme();
  if (row.onPress)
    return <NavigationRow row={{ ...row, onPress: row.onPress }} />;
  if (row.monospace || row.stacked) return <StackedValueRow row={row} />;
  return (
    <ListItem
      colors={rowColors(theme)}
      modifiers={[fillMaxWidth(), composeTestID(row.testID ?? row.id)]}
    >
      <ValueLabel row={row} />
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
}

export function GaugeRow({
  row,
}: {
  row: NativeFormGaugeRow;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <ListItem
      colors={rowColors(theme)}
      modifiers={[
        fillMaxWidth(),
        semantics({ contentDescription: `${row.label}, ${row.valueLabel}` }),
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
            color={gaugeColor(theme, row.tone)}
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
}

export function ButtonRow({
  row,
}: {
  row: NativeFormButtonRow;
}): React.JSX.Element {
  const { theme } = useTheme();
  const color = buttonRowColor(theme, row);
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

function NoteGlyph({
  row,
}: {
  row: NativeFormNoteRow;
}): React.JSX.Element | null {
  const { theme } = useTheme();
  if (row.busy) return <Spinner edge={16} />;
  const icon = androidIcon(row.symbol);
  return icon ? (
    <Icon source={icon} tint={toneColor(theme, row.tone)} size={16} />
  ) : null;
}

export function NoteRow({
  row,
}: {
  row: NativeFormNoteRow;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <Row
      verticalAlignment={row.busy ? "center" : "top"}
      horizontalArrangement={{ spacedBy: 10 }}
      modifiers={[fillMaxWidth(), padding(16, 14, 16, 14)]}
    >
      <NoteGlyph row={row} />
      <Text
        color={toneColor(theme, row.tone)}
        style={{ typography: "bodySmall" }}
      >
        {row.text}
      </Text>
    </Row>
  );
}
