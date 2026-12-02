import {
  Shape,
  type ShapeJSXElement,
  type TextFieldColors,
} from "@expo/ui/jetpack-compose";
import type { OpenCuriaTheme } from "./theme";

const TRANSPARENT = "#00000000";
const RADIUS = 12;

/** Ink outlined field: border and label ink when focused, neutral otherwise. */
export function outlinedFieldColors(theme: OpenCuriaTheme): TextFieldColors {
  return {
    focusedTextColor: theme.text,
    unfocusedTextColor: theme.text,
    disabledTextColor: theme.subtleText,
    focusedContainerColor: TRANSPARENT,
    unfocusedContainerColor: TRANSPARENT,
    disabledContainerColor: TRANSPARENT,
    cursorColor: theme.text,
    errorCursorColor: theme.danger,
    focusedIndicatorColor: theme.text,
    unfocusedIndicatorColor: theme.separator,
    disabledIndicatorColor: theme.separator,
    errorIndicatorColor: theme.danger,
    focusedLabelColor: theme.text,
    unfocusedLabelColor: theme.mutedText,
    disabledLabelColor: theme.subtleText,
    errorLabelColor: theme.danger,
    focusedPlaceholderColor: theme.subtleText,
    unfocusedPlaceholderColor: theme.subtleText,
    focusedLeadingIconColor: theme.mutedText,
    unfocusedLeadingIconColor: theme.mutedText,
    focusedTrailingIconColor: theme.mutedText,
    unfocusedTrailingIconColor: theme.mutedText,
    disabledTrailingIconColor: theme.subtleText,
  };
}

/** Rounded 12dp outline shared by text and picker fields. */
export function outlinedFieldShape(): ShapeJSXElement {
  return Shape.RoundedCorner({
    cornerRadii: {
      topStart: RADIUS,
      topEnd: RADIUS,
      bottomStart: RADIUS,
      bottomEnd: RADIUS,
    },
  });
}

/** Ink caret handles over a neutral highlight instead of the seed color. */
export function fieldSelectionColors(theme: OpenCuriaTheme): {
  handleColor: string;
  backgroundColor: string;
} {
  return { handleColor: theme.text, backgroundColor: theme.separator };
}
