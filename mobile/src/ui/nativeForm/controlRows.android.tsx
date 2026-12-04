/** Material rows with a control: toggle, stepper and segmented choice. */
import React from "react";
import {
  Box,
  FilledTonalIconButton,
  Icon,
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
import { bundledIcon } from "../androidIcons";
import type {
  NativeFormSegmentedRow,
  NativeFormStepperRow,
  NativeFormToggleRow,
} from "../NativeForm.types";
import { SegmentedChoiceRow } from "../SegmentedChoiceRow.android";
import { useTheme, type OpenCuriaTheme } from "../theme";
import { spokenLabel, toneColor } from "./shared";
import { LeadingIcon, rowColors, switchColors } from "./parts.android";

function RowLabel({
  label,
  inactive,
}: {
  label: string;
  inactive: boolean | undefined;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <ListItem.HeadlineContent>
      <Text
        color={inactive ? theme.subtleText : theme.text}
        style={{ typography: "bodyLarge" }}
      >
        {label}
      </Text>
    </ListItem.HeadlineContent>
  );
}

export function ToggleRow({
  row,
}: {
  row: NativeFormToggleRow;
}): React.JSX.Element {
  const { theme } = useTheme();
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
      <RowLabel label={row.label} inactive={row.disabled} />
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
}

function stepColors(theme: OpenCuriaTheme) {
  return {
    containerColor: theme.controlFill,
    contentColor: theme.text,
    disabledContainerColor: theme.controlFill,
    disabledContentColor: theme.subtleText,
  };
}

function StepButton({
  row,
  direction,
}: {
  row: NativeFormStepperRow;
  direction: -1 | 1;
}): React.JSX.Element {
  const { theme } = useTheme();
  const up = direction === 1;
  const canStep = up ? row.value < row.max : row.value > row.min;
  return (
    <FilledTonalIconButton
      enabled={!row.disabled && canStep}
      colors={stepColors(theme)}
      onClick={() => {
        const next = row.value + direction * row.step;
        row.onChange(up ? Math.min(row.max, next) : Math.max(row.min, next));
      }}
      modifiers={[
        semantics({
          contentDescription: `${up ? "Increase" : "Decrease"} ${row.label}`,
        }),
      ]}
    >
      <Icon source={bundledIcon(up ? "plus" : "minus")} size={20} />
    </FilledTonalIconButton>
  );
}

export function StepperRow({
  row,
}: {
  row: NativeFormStepperRow;
}): React.JSX.Element {
  const { theme } = useTheme();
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
      <RowLabel label={row.label} inactive={row.disabled} />
      <ListItem.SupportingContent>
        <Text color={theme.mutedText} style={{ typography: "bodyMedium" }}>
          {row.format(row.value)}
        </Text>
      </ListItem.SupportingContent>
      <ListItem.TrailingContent>
        <Row verticalAlignment="center" horizontalArrangement={{ spacedBy: 8 }}>
          <StepButton row={row} direction={-1} />
          <StepButton row={row} direction={1} />
        </Row>
      </ListItem.TrailingContent>
    </ListItem>
  );
}

export function SegmentedRow({
  row,
}: {
  row: NativeFormSegmentedRow;
}): React.JSX.Element {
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
}
