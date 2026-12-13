/** Material rendering of one `NativeForm` row by kind. */
import React from "react";
import type { NativeFormRow } from "../NativeForm.types";
import { renderFormRow, type FormRowRenderers } from "./shared";
import { HeaderRow, ItemRow } from "./ItemRow.android";
import { DateRow, PickerRow, TextRow, WeekdaysRow } from "./fieldRows.android";
import { CardRow, LinkRow, ProfileRow } from "./contentRows.android";
import { SegmentedRow, StepperRow, ToggleRow } from "./controlRows.android";
import { ButtonRow, GaugeRow, NoteRow, ValueRow } from "./valueRows.android";

const RENDERERS: FormRowRenderers = {
  item: (row) => <ItemRow row={row} />,
  header: (row) => <HeaderRow row={row} top={8} />,
  link: (row) => <LinkRow row={row} />,
  profile: (row) => <ProfileRow row={row} top={8} />,
  card: (row) => <CardRow row={row} />,
  text: (row) => <TextRow row={row} />,
  picker: (row) => <PickerRow row={row} />,
  toggle: (row) => <ToggleRow row={row} />,
  stepper: (row) => <StepperRow row={row} />,
  segmented: (row) => <SegmentedRow row={row} />,
  weekdays: (row) => <WeekdaysRow row={row} />,
  date: (row) => <DateRow row={row} />,
  value: (row) => <ValueRow row={row} />,
  gauge: (row) => <GaugeRow row={row} />,
  button: (row) => <ButtonRow row={row} />,
  note: (row) => <NoteRow row={row} />,
};

/** A grouped row; hero and profile rows render in `FormSection` instead. */
export function FormRow({
  row,
}: {
  row: NativeFormRow;
}): React.JSX.Element | null {
  return renderFormRow(RENDERERS, row.kind, row);
}
