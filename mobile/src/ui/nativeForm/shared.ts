/** Rules both platform renderings of `NativeForm` share. */

import type {
  NativeFormItemRow,
  NativeFormPickerRow,
  NativeFormTone,
} from "../NativeForm.types";
import type { OpenCuriaTheme } from "../theme";

/** Ink for a tone; color only for status and destructive text. */
export function toneColor(
  theme: OpenCuriaTheme,
  tone: NativeFormTone = "muted",
): string {
  switch (tone) {
    case "default":
      return theme.text;
    case "accent":
      return theme.primary;
    case "success":
      return theme.success;
    case "warning":
      return theme.warning;
    case "danger":
      return theme.danger;
    default:
      return theme.mutedText;
  }
}

/** What a screen reader says for a row: its non-empty parts, comma separated. */
export function spokenLabel(
  ...parts: Array<string | null | undefined | false>
): string {
  return parts.filter(Boolean).join(", ");
}

/** An item row's label: leading text and caption, title and subtitle. */
export function itemRowLabel(row: NativeFormItemRow): string {
  const leading = [row.leadingText, row.leadingCaption]
    .filter(Boolean)
    .join(" ");
  return spokenLabel(leading, row.title, row.subtitle);
}

/** The option of a picker with `value`, if any. */
export function pickerOption(row: NativeFormPickerRow, value: string) {
  return row.groups
    .flatMap((group) => group.options)
    .find((option) => option.value === value);
}

/** A progress value limited to 0…1. */
export function unitProgress(value: number): number {
  return Math.min(1, Math.max(0, value));
}
