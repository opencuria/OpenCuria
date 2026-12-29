/** Rules both platform renderings of `NativeForm` share. */

import type React from "react";
import type { NativeSymbol } from "../controls.types";
import type {
  NativeFormAccessory,
  NativeFormButtonRow,
  NativeFormHeaderRow,
  NativeFormItemRow,
  NativeFormPickerRow,
  NativeFormRow,
  NativeFormStatus,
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

/** An item row's label: leading text and caption, title, subtitle and badge. */
export function itemRowLabel(row: NativeFormItemRow): string {
  const leading = [row.leadingText, row.leadingCaption]
    .filter(Boolean)
    .join(" ");
  const badge = !row.accessory && row.badge;
  return spokenLabel(leading, row.title, row.subtitle, badge);
}

/** An agenda row's times and caption, in the ink of its tone. */
export interface LeadingTimesView {
  text: string;
  caption: string | undefined;
  color: string;
}

/** A platform's views for what leads an item row. */
export interface ItemLeadingViews {
  times: (times: LeadingTimesView) => React.JSX.Element;
  /** The symbol on a tile, or the image filling it. */
  tile: (
    art: Pick<NativeFormItemRow, "symbol" | "image">,
    theme: OpenCuriaTheme,
  ) => React.JSX.Element;
  symbol: (
    symbol: NativeSymbol,
    color: string | undefined,
    theme: OpenCuriaTheme,
  ) => React.JSX.Element;
}

/** What leads an item row, in this order: times, a tile or image, a symbol. */
export function renderItemLeading(
  row: NativeFormItemRow,
  theme: OpenCuriaTheme,
  views: ItemLeadingViews,
): React.JSX.Element | null {
  if (row.leadingText) {
    const color = toneColor(theme, row.leadingTone ?? "default");
    const caption = row.leadingCaption;
    return views.times({ text: row.leadingText, caption, color });
  }
  if (row.image || (row.symbol && row.tile))
    return views.tile({ symbol: row.symbol, image: row.image }, theme);
  if (!row.symbol) return null;
  const status = row.symbolStatus;
  const color = status ? statusColor(status, theme) : undefined;
  return views.symbol(row.symbol, color, theme);
}

/** A secondary line, led by a status dot or by a spinner while busy. */
export interface StatusLineProps {
  text: string;
  tone?: NativeFormTone | undefined;
  status?: NativeFormStatus | undefined;
  busy?: boolean | undefined;
  /** Under a header: centered, wrapping to a second line. */
  centered?: boolean;
}

/** The status line under a header's title, when it has a subtitle. */
export function headerStatusLine(
  row: NativeFormHeaderRow,
): StatusLineProps | null {
  if (!row.subtitle) return null;
  const { subtitleTone: tone, status, busy } = row;
  return { text: row.subtitle, tone, status, busy, centered: true };
}

/** A row's trailing capsule with its own target, e.g. "Install". */
export interface AccessoryButtonProps {
  accessory: NativeFormAccessory;
  /** The row is disabled, and its capsule with it. */
  inactive?: boolean | undefined;
}

/** What a screen reader says for an accessory. */
export function accessoryLabel(accessory: NativeFormAccessory): string {
  return accessory.accessibilityLabel ?? accessory.title;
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
