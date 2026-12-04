/** SwiftUI rows with a control: toggle, picker, stepper and segmented choice. */
import React from "react";
import {
  HStack,
  Picker,
  Section,
  Spacer,
  Stepper,
  Text,
  Toggle,
  VStack,
} from "@expo/ui/swift-ui";
import {
  accessibilityLabel,
  disabled,
  font,
  foregroundStyle,
  labelsHidden,
  monospacedDigit,
  pickerStyle,
  tag,
  tint,
} from "@expo/ui/swift-ui/modifiers";
import type {
  NativeFormPickerRow,
  NativeFormSegmentedRow,
  NativeFormStepperRow,
  NativeFormToggleRow,
} from "../NativeForm.types";
import { switchOnColor } from "../statusColors";
import { useTheme } from "../theme";
import { pickerOption, spokenLabel, toneColor } from "./shared";
import { LeadingSymbol, type RowSurface } from "./parts.ios";

interface RowProps<Row> {
  row: Row;
  surface: RowSurface;
}

export function ToggleRow({
  row,
  surface,
}: RowProps<NativeFormToggleRow>): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <Toggle
      isOn={row.value}
      testID={row.testID ?? row.id}
      onIsOnChange={row.onChange}
      modifiers={[
        // An ink tint would put the white knob on white in dark mode.
        tint(switchOnColor(theme)),
        disabled(Boolean(row.disabled)),
        accessibilityLabel(spokenLabel(row.label, row.subtitle)),
        ...surface,
      ]}
    >
      <HStack spacing={14}>
        {row.symbol ? <LeadingSymbol symbol={row.symbol} /> : null}
        <VStack alignment="leading" spacing={2}>
          <Text modifiers={[foregroundStyle(theme.text)]}>{row.label}</Text>
          {row.subtitle ? (
            <Text
              modifiers={[
                font({ textStyle: "footnote" }),
                foregroundStyle(toneColor(theme, row.subtitleTone)),
              ]}
            >
              {row.subtitle}
            </Text>
          ) : null}
        </VStack>
      </HStack>
    </Toggle>
  );
}

/** The options of a picker group, tagged with their values. */
function pickerOptions(
  options: NativeFormPickerRow["groups"][number]["options"],
  keyPrefix: string,
): React.JSX.Element[] {
  return options.map((option) => (
    <Text
      key={`${keyPrefix}${option.value}`}
      modifiers={[tag(option.value), disabled(Boolean(option.disabled))]}
    >
      {option.label}
    </Text>
  ));
}

export function PickerRow({
  row,
  surface,
}: RowProps<NativeFormPickerRow>): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <Picker
      label={
        row.symbol ? (
          <HStack spacing={14}>
            <LeadingSymbol symbol={row.symbol} />
            <Text modifiers={[foregroundStyle(theme.text)]}>{row.label}</Text>
          </HStack>
        ) : (
          row.label
        )
      }
      selection={row.value}
      testID={row.testID ?? row.id}
      onSelectionChange={(value: string) => {
        const option = pickerOption(row, value);
        if (option && !option.disabled) row.onChange(value);
      }}
      modifiers={[
        pickerStyle("menu"),
        tint(theme.primary),
        disabled(Boolean(row.disabled)),
        accessibilityLabel(row.label),
        ...surface,
      ]}
    >
      {row.groups.map((group, index) =>
        group.title ? (
          <Section key={group.title} title={group.title}>
            {pickerOptions(group.options, "")}
          </Section>
        ) : (
          pickerOptions(group.options, `${String(index)}-`)
        ),
      )}
    </Picker>
  );
}

export function StepperRow({
  row,
  surface,
}: RowProps<NativeFormStepperRow>): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <HStack modifiers={surface}>
      <Text modifiers={[foregroundStyle(theme.text)]}>{row.label}</Text>
      <Spacer />
      <Text modifiers={[foregroundStyle(theme.mutedText), monospacedDigit()]}>
        {row.format(row.value)}
      </Text>
      <Stepper
        label={row.label}
        value={row.value}
        min={row.min}
        max={row.max}
        step={row.step}
        onValueChange={(value) => {
          row.onChange(Math.min(row.max, Math.max(row.min, value)));
        }}
        modifiers={[
          labelsHidden(),
          disabled(Boolean(row.disabled)),
          accessibilityLabel(`${row.label}, ${row.format(row.value)}`),
        ]}
      />
    </HStack>
  );
}

export function SegmentedRow({
  row,
  surface,
}: RowProps<NativeFormSegmentedRow>): React.JSX.Element {
  return (
    <Picker
      label={row.label}
      selection={row.value}
      testID={row.testID ?? row.id}
      onSelectionChange={(value: string) => {
        if (value !== row.value) row.onChange(value);
      }}
      modifiers={[
        pickerStyle("segmented"),
        labelsHidden(),
        disabled(Boolean(row.disabled)),
        ...surface,
      ]}
    >
      {row.options.map((option) => (
        <Text
          key={option.value}
          modifiers={[
            tag(option.value),
            ...(option.accessibilityLabel
              ? [accessibilityLabel(option.accessibilityLabel)]
              : []),
          ]}
        >
          {option.label}
        </Text>
      ))}
    </Picker>
  );
}
