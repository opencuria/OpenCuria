/** Material rows with a control: toggle, stepper and segmented choice. */
import React from "react";
import {
  Box,
  FilledTonalIconButton,
  Icon,
  ListItem,
  Row,
  Switch,
} from "@expo/ui/jetpack-compose";
import {
  fillMaxWidth,
  padding,
  semantics,
} from "@expo/ui/jetpack-compose/modifiers";
import { bundledIcon } from "../androidIcons";
import type {
  NativeFormSegmentedRow,
  NativeFormStepperRow,
  NativeFormToggleRow,
} from "../NativeForm.types";
import { SegmentedChoiceRow } from "../SegmentedChoiceRow.android";
import { useTheme, type OpenCuriaTheme } from "../theme";
import { spokenLabel } from "./shared";
import {
  RowHeadline,
  RowSupportingText,
  listRowModifiers,
  rowColors,
  switchColors,
} from "./parts.android";

export function ToggleRow({
  row,
}: {
  row: NativeFormToggleRow;
}): React.JSX.Element {
  const { theme } = useTheme();
  const toggle = () => {
    row.onChange(!row.value);
  };
  return (
    <ListItem
      colors={rowColors(theme)}
      modifiers={listRowModifiers(
        row,
        spokenLabel(row.label, row.subtitle),
        row.disabled ? null : toggle,
      )}
    >
      <RowHeadline
        label={row.label}
        symbol={row.symbol}
        inactive={row.disabled}
      />
      {row.subtitle ? (
        <RowSupportingText text={row.subtitle} tone={row.subtitleTone} />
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
      modifiers={listRowModifiers(
        row,
        `${row.label}, ${row.format(row.value)}`,
      )}
    >
      <RowHeadline label={row.label} inactive={row.disabled} />
      <RowSupportingText text={row.format(row.value)} />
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
