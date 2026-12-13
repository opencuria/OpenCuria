/** SwiftUI rendering of one `NativeForm` row by kind. */
import React from "react";
import { listRowBackground } from "@expo/ui/swift-ui/modifiers";
import type { NativeFormRow } from "../NativeForm.types";
import { useTheme } from "../theme";
import { renderFormRow, type FormRowRenderers } from "./shared";
import type { RowSurface } from "./parts.ios";
import { HeaderRow, ItemRow } from "./ItemRow.ios";
import {
  CardRow,
  DateRow,
  LinkRow,
  ProfileRow,
  TextRow,
  WeekdaysRow,
} from "./rows.ios";
import {
  PickerRow,
  SegmentedRow,
  StepperRow,
  ToggleRow,
} from "./controlRows.ios";
import { ButtonRow, GaugeRow, NoteRow, ValueRow } from "./valueRows.ios";

const RENDERERS: FormRowRenderers<[RowSurface]> = {
  item: (row, surface) => <ItemRow row={row} surface={surface} />,
  header: (row) => <HeaderRow row={row} />,
  link: (row, surface) => <LinkRow row={row} surface={surface} />,
  profile: (row) => <ProfileRow row={row} />,
  card: (row, surface) => <CardRow row={row} surface={surface} />,
  text: (row, surface) => <TextRow row={row} surface={surface} />,
  toggle: (row, surface) => <ToggleRow row={row} surface={surface} />,
  picker: (row, surface) => <PickerRow row={row} surface={surface} />,
  stepper: (row, surface) => <StepperRow row={row} surface={surface} />,
  value: (row, surface) => <ValueRow row={row} surface={surface} />,
  segmented: (row, surface) => <SegmentedRow row={row} surface={surface} />,
  weekdays: (row, surface) => <WeekdaysRow row={row} surface={surface} />,
  date: (row, surface) => <DateRow row={row} surface={surface} />,
  gauge: (row, surface) => <GaugeRow row={row} surface={surface} />,
  button: (row, surface) => <ButtonRow row={row} surface={surface} />,
  note: (row, surface) => <NoteRow row={row} surface={surface} />,
};

export function Row({ row }: { row: NativeFormRow }): React.JSX.Element | null {
  const { theme } = useTheme();
  // Grouped rows sit on a card on the canvas; hero and profile rows do not.
  const surface: RowSurface = [listRowBackground(theme.card)];
  return renderFormRow(RENDERERS, row.kind, row, surface);
}
