/** Rules both platform renderings of `NativeForm` share. */

import type React from "react";
import type {
  NativeFormButtonRow,
  NativeFormItemRow,
  NativeFormPickerRow,
  NativeFormRow,
  NativeFormTone,
} from "../NativeForm.types";
import { statusColor } from "../statusColors";
import type { OpenCuriaTheme } from "../theme";

type FormRowKind = NativeFormRow["kind"];
type FormRowOf<K extends FormRowKind> = Extract<NativeFormRow, { kind: K }>;

/** One renderer per row kind, each taking its own row type. */
export type FormRowRenderers<Args extends unknown[] = []> = {
  [K in FormRowKind]: (
    row: FormRowOf<K>,
    ...args: Args
  ) => React.JSX.Element | null;
};

/** Renders a row with the renderer of its kind. */
export function renderFormRow<K extends FormRowKind, Args extends unknown[]>(
  renderers: FormRowRenderers<Args>,
  kind: K,
  row: FormRowOf<K>,
  ...args: Args
): React.JSX.Element | null {
  return renderers[kind](row, ...args);
}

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
  ...parts: (string | null | undefined | false)[]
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

/** A gauge fills in the status colors once it nears or reaches its limit. */
export function gaugeColor(
  theme: OpenCuriaTheme,
  tone: NativeFormTone | undefined,
): string {
  if (tone === "danger") return statusColor("critical", theme);
  if (tone === "warning") return statusColor("attention", theme);
  return theme.primary;
}

/** Ink of a button row: quiet while disabled, red when destructive. */
export function buttonRowColor(
  theme: OpenCuriaTheme,
  row: NativeFormButtonRow,
): string {
  if (row.disabled) return theme.subtleText;
  return row.destructive ? theme.danger : theme.text;
}
