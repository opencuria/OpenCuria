/** One sample row of every `NativeForm` row kind, for the platform renderers' tests. */
import type { NativeFormRow } from "../NativeForm.types";

type RowKind = NativeFormRow["kind"];
type RowOf<K extends RowKind> = Extract<NativeFormRow, { kind: K }>;

/** Builders of the sample rows; each id is the kind. */
const SAMPLES: { [K in RowKind]: () => RowOf<K> } = {
  item: () => ({
    kind: "item",
    id: "item",
    title: "Backend",
    onPress: jest.fn(),
  }),
  header: () => ({
    kind: "header",
    id: "header",
    title: "Box",
    symbol: "server.rack",
    actions: [{ id: "start", title: "Start", symbol: "play" }],
    onAction: jest.fn(),
  }),
  link: () => ({ kind: "link", id: "link", title: "Models", route: "models" }),
  profile: () => ({
    kind: "profile",
    id: "profile",
    initials: "AL",
    title: "Ada Lovelace",
  }),
  card: () => ({
    kind: "card",
    id: "card",
    title: "Acme",
    actionTitle: "Switch",
    onAction: jest.fn(),
  }),
  text: () => ({
    kind: "text",
    id: "text",
    label: "Name",
    value: "Box",
    onChange: jest.fn(),
  }),
  toggle: () => ({
    kind: "toggle",
    id: "toggle",
    label: "Notify",
    value: true,
    onChange: jest.fn(),
  }),
  picker: () => ({
    kind: "picker",
    id: "picker",
    label: "Model",
    value: "fast",
    groups: [{ options: [{ value: "fast", label: "Fast" }] }],
    onChange: jest.fn(),
  }),
  stepper: () => ({
    kind: "stepper",
    id: "stepper",
    label: "CPUs",
    value: 2,
    min: 1,
    max: 8,
    step: 1,
    format: String,
    onChange: jest.fn(),
  }),
  segmented: () => ({
    kind: "segmented",
    id: "segmented",
    label: "Repeat",
    value: "day",
    options: [
      { value: "day", label: "Day" },
      { value: "week", label: "Week" },
    ],
    onChange: jest.fn(),
  }),
  weekdays: () => ({
    kind: "weekdays",
    id: "weekdays",
    label: "Days",
    value: [0],
    onChange: jest.fn(),
  }),
  date: () => ({
    kind: "date",
    id: "date",
    label: "Run at",
    mode: "time",
    value: "09:30",
    onChange: jest.fn(),
  }),
  value: () => ({
    kind: "value",
    id: "value",
    label: "Region",
    value: "Frankfurt",
  }),
  gauge: () => ({
    kind: "gauge",
    id: "gauge",
    label: "Disk",
    value: 0.5,
    valueLabel: "50 GB",
  }),
  button: () => ({
    kind: "button",
    id: "button",
    title: "Restart",
    onPress: jest.fn(),
  }),
  note: () => ({
    kind: "note",
    id: "note",
    text: "Changes apply on the next start.",
  }),
};

/** A sample row of `kind` with fresh handlers; its id is the kind. */
export function sampleRow<K extends RowKind>(kind: K): RowOf<K> {
  return SAMPLES[kind]();
}

/** Every row kind. */
export const ROW_KINDS: readonly RowKind[] = [
  "item",
  "header",
  "link",
  "profile",
  "card",
  "text",
  "toggle",
  "picker",
  "stepper",
  "value",
  "segmented",
  "weekdays",
  "date",
  "gauge",
  "button",
  "note",
];
