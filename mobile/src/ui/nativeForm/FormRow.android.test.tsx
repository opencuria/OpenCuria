import { render } from "@testing-library/react-native";
import type { NativeFormRow } from "../NativeForm.types";
import {
  describedAs,
  modifierOf,
  nativeViews,
  viewsWithModifier,
} from "../testing.fixtures";
import { ThemeProvider } from "../theme";
import { FormRow } from "./FormRow.android";
import { ROW_KINDS, sampleRow } from "./rowKinds.fixtures";

type HostElement = ReturnType<typeof nativeViews>[number];

function withTestID(id: string): HostElement[] {
  return viewsWithModifier("testID").filter(
    (view) => modifierOf(view, "testID")?.["testID"] === id,
  );
}

/** The Compose view only the renderer of each kind draws for its sample row. */
const MARKS: Record<NativeFormRow["kind"], () => HostElement[]> = {
  item: () => withTestID("item"),
  header: () => withTestID("header-start"),
  link: () => withTestID("link"),
  profile: () => nativeViews({ text: "AL" }),
  card: () => withTestID("card"),
  text: () => nativeViews({ singleLine: true }),
  toggle: () => nativeViews({ value: true, enabled: true }),
  picker: () => nativeViews({ expanded: false }),
  stepper: () => describedAs("Increase CPUs"),
  value: () => withTestID("value"),
  segmented: () => viewsWithModifier("selectableGroup"),
  weekdays: () => withTestID("weekdays-0"),
  date: () => withTestID("date"),
  gauge: () => nativeViews({ progress: 0.5 }),
  button: () => withTestID("button"),
  note: () => nativeViews({ text: "Changes apply on the next start." }),
};

function show(row: NativeFormRow) {
  render(
    <ThemeProvider initialMode="light">
      <FormRow row={row} />
    </ThemeProvider>,
  );
}

describe("FormRow (Android)", () => {
  it.each(ROW_KINDS)("renders a %s row with its own renderer", (kind) => {
    show(sampleRow(kind));
    expect(MARKS[kind]()).not.toHaveLength(0);
    for (const other of ROW_KINDS)
      if (other !== kind)
        expect([other, MARKS[other]().length]).toEqual([other, 0]);
  });

  it.each(["header", "profile"] as const)(
    "sets a %s row 8 dp below the top bar",
    (kind) => {
      show(sampleRow(kind));
      const hero = viewsWithModifier("padding").find(
        (view) => modifierOf(view, "padding")?.["bottom"] === 8,
      );
      expect(hero && modifierOf(hero, "padding")).toMatchObject({
        start: 16,
        top: 8,
        end: 16,
      });
    },
  );
});
