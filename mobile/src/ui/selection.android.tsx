import React from "react";
import {
  Checkbox,
  Column,
  Host,
  RadioButton,
  Row,
  Text,
} from "@expo/ui/jetpack-compose";
import {
  padding,
  selectable,
  toggleable,
  fillMaxWidth,
  semantics,
  weight,
} from "@expo/ui/jetpack-compose/modifiers";
import type {
  NativeOptionProps,
  NativeSegmentedPickerProps,
  OptionRowMetrics,
} from "./selection.types";
import { SegmentedChoiceRow } from "./SegmentedChoiceRow.android";
import { useTheme } from "./theme";

/** A 24dp radio or checkbox beside a bodyLarge label, as in a Material list. */
export const OPTION_ROW: OptionRowMetrics = {
  inset: 16,
  indicator: 24,
  gap: 16,
  minHeight: 48,
  fontSize: 16,
  lineHeight: 24,
};

export function NativeSegmentedPicker(
  props: NativeSegmentedPickerProps,
): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <Host
      matchContents={{ vertical: true }}
      colorScheme={theme.scheme}
      seedColor={theme.seed}
      ignoreSafeAreaKeyboardInsets
    >
      <SegmentedChoiceRow {...props} />
    </Host>
  );
}

/**
 * A choice row with a leading radio (one choice) or checkbox (any number).
 * Its height follows the label and description, unlike a Material list item
 * with its fixed two- and three-line heights; the whole row is the target.
 */
export function NativeOption(props: NativeOptionProps): React.JSX.Element {
  const { theme } = useTheme();
  const vertical = (OPTION_ROW.minHeight - OPTION_ROW.lineHeight) / 2;
  return (
    <Host
      matchContents={{ vertical: true }}
      colorScheme={theme.scheme}
      seedColor={theme.seed}
      ignoreSafeAreaKeyboardInsets
    >
      <Row
        verticalAlignment="top"
        horizontalArrangement={{ spacedBy: OPTION_ROW.gap }}
        modifiers={[
          fillMaxWidth(),
          semantics({
            contentDescription: [props.label, props.description]
              .filter(Boolean)
              .join(", "),
          }),
          ...(!props.disabled
            ? [
                props.multiple
                  ? toggleable(props.selected, props.onPress, {
                      role: "checkbox",
                    })
                  : selectable(props.selected, props.onPress, "radioButton"),
              ]
            : []),
          padding(OPTION_ROW.inset, vertical, OPTION_ROW.inset, vertical),
        ]}
      >
        {props.multiple ? (
          <Checkbox
            value={props.selected}
            enabled={!props.disabled}
            colors={{
              checkedColor: theme.primary,
              checkmarkColor: theme.primaryForeground,
              uncheckedColor: theme.mutedText,
              disabledCheckedColor: theme.subtleText,
              disabledUncheckedColor: theme.subtleText,
            }}
          />
        ) : (
          <RadioButton
            selected={props.selected}
            enabled={!props.disabled}
            colors={{
              selectedColor: theme.primary,
              unselectedColor: theme.mutedText,
              disabledSelectedColor: theme.subtleText,
              disabledUnselectedColor: theme.subtleText,
            }}
          />
        )}
        <Column verticalArrangement={{ spacedBy: 2 }} modifiers={[weight(1)]}>
          <Text
            color={props.disabled ? theme.subtleText : theme.text}
            style={{
              fontSize: OPTION_ROW.fontSize,
              lineHeight: OPTION_ROW.lineHeight,
            }}
          >
            {props.label}
          </Text>
          {props.description ? (
            <Text
              color={theme.mutedText}
              style={{ fontSize: 14, lineHeight: 20 }}
            >
              {props.description}
            </Text>
          ) : null}
        </Column>
      </Row>
    </Host>
  );
}
