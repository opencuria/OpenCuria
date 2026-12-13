/** Readers for the rows that section builders return, shared by their tests. */
import type { NativeFormRow, NativeFormSection } from "./NativeForm.types";

type Rows = NativeFormRow[] | NativeFormSection[] | undefined;

function allRows(rows: Rows): NativeFormRow[] {
  return (rows ?? []).flatMap((entry) =>
    "rows" in entry ? entry.rows : [entry],
  );
}

/** The ids of every row, in order. */
export function rowIds(rows: Rows): string[] {
  return allRows(rows).map((row) => row.id);
}

/** Whether a row with `id` is among the rows or sections. */
export function hasRow(rows: Rows, id: string): boolean {
  return rowIds(rows).includes(id);
}

/** The row with `id` among the rows or sections; throws when it is missing. */
export function rowById(rows: Rows, id: string): NativeFormRow {
  const row = allRows(rows).find((entry) => entry.id === id);
  if (!row) throw new Error(`No row "${id}" in ${rowIds(rows).join(", ")}.`);
  return row;
}

/** The row with `id` as `kind`; throws for another kind. */
export function rowOfKind<Kind extends NativeFormRow["kind"]>(
  rows: Rows,
  id: string,
  kind: Kind,
): Extract<NativeFormRow, { kind: Kind }> {
  const row = rowById(rows, id);
  if (row.kind !== kind) throw new Error(`Row "${id}" is a ${row.kind} row.`);
  return row as Extract<NativeFormRow, { kind: Kind }>;
}

/** Presses the row with `id` (a button, value, item or link row). */
export function pressRow(rows: Rows, id: string): void {
  const row = rowById(rows, id);
  if (!("onPress" in row) || !row.onPress)
    throw new Error(`Row "${id}" cannot be pressed.`);
  row.onPress();
}

/** Enters `value` into the text, picker, segmented or date row with `id`. */
export function enterRow(rows: Rows, id: string, value: string): void {
  const row = rowById(rows, id);
  if (
    row.kind !== "text" &&
    row.kind !== "picker" &&
    row.kind !== "segmented" &&
    row.kind !== "date"
  )
    throw new Error(`Row "${id}" takes no text.`);
  row.onChange(value);
}

/** Switches the toggle row with `id`. */
export function toggleRow(rows: Rows, id: string, value: boolean): void {
  rowOfKind(rows, id, "toggle").onChange(value);
}
