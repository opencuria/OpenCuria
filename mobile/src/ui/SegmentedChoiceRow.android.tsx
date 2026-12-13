import React from "react";
import { Box, Row, Text } from "@expo/ui/jetpack-compose";
import {
  Shapes,
  background,
  clip,
  dropShadow,
  fillMaxHeight,
  fillMaxWidth,
  height,
  paddingAll,
  selectable,
  selectableGroup,
  semantics,
  testID,
  tween,
  weight,
} from "@expo/ui/jetpack-compose/modifiers";
import type { NativeSegmentedPickerProps } from "./selection.types";
import { useTheme } from "./theme";

const SEGMENT_SHAPE = Shapes.RoundedCorner(9);
const TRANSPARENT = "#00000000";

/**
 * Compose segmented choice: Material's SegmentedButton reserves a checkmark
 * and a 58dp minimum per segment, so five or more labels no longer fit a
 * phone. Each segment is a selectable radio in a selectable group. Renders
 * inside an existing Compose host, e.g. a form row.
 */
export function SegmentedChoiceRow(
  props: NativeSegmentedPickerProps & { disabled?: boolean | undefined },
): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <Row
      verticalAlignment="center"
      horizontalArrangement={{ spacedBy: 2 }}
      modifiers={[
        fillMaxWidth(),
        height(40),
        clip(Shapes.RoundedCorner(12)),
        background(theme.controlFill),
        paddingAll(3),
        selectableGroup(),
        ...(props.testID ? [testID(props.testID)] : []),
      ]}
    >
      {props.options.map((option) => {
        const selected = option.value === props.value;
        return (
          <Box
            key={option.value}
            contentAlignment="center"
            modifiers={[
              weight(1),
              fillMaxHeight(),
              ...(selected
                ? [
                    dropShadow(SEGMENT_SHAPE, {
                      radius: 3,
                      offsetY: 1,
                      alpha: 0.14,
                    }),
                  ]
                : []),
              clip(SEGMENT_SHAPE),
              background(selected ? theme.raised : TRANSPARENT, {
                animationSpec: tween({ durationMillis: 150 }),
              }),
              ...(props.disabled
                ? []
                : [
                    selectable(
                      selected,
                      () => {
                        if (!selected) props.onChange(option.value);
                      },
                      "radioButton",
                    ),
                  ]),
              semantics({
                contentDescription: option.accessibilityLabel ?? option.label,
              }),
            ]}
          >
            <Text
              color={
                props.disabled
                  ? theme.subtleText
                  : selected
                    ? theme.text
                    : theme.mutedText
              }
              maxLines={1}
              softWrap={false}
              overflow="ellipsis"
              style={{ fontSize: 14, fontWeight: selected ? "600" : "500" }}
            >
              {option.label}
            </Text>
          </Box>
        );
      })}
    </Row>
  );
}
