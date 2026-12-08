import { render } from "@testing-library/react-native";
import type { NativeFormRow } from "../NativeForm.types";
import {
  modifierOf,
  nativeViews,
  viewsWithModifier,
} from "../testing.fixtures";
import { ThemeProvider, getTheme } from "../theme";
import { Row } from "./FormRow.ios";
import { ROW_KINDS, sampleRow } from "./rowKinds.fixtures";

type HostElement = ReturnType<typeof nativeViews>[number];

const dark = getTheme("dark");

function withStyle(type: string, style: string): HostElement[] {
  return viewsWithModifier(type).filter(
    (view) => modifierOf(view, type)?.["style"] === style,
  );
}

/** The SwiftUI view only the renderer of each kind draws for its sample row. */
const MARKS: Record<NativeFormRow["kind"], () => HostElement[]> = {
  item: () => nativeViews({ testID: "item" }),
  header: () => nativeViews({ testID: "header-start" }),
  link: () => nativeViews({ value: "models" }),
  profile: () => nativeViews({ text: "AL" }),
  card: () => nativeViews({ testID: "card" }),
  text: () => nativeViews({ placeholder: "Name" }),
  toggle: () => nativeViews({ isOn: true }),
  picker: () => withStyle("pickerStyle", "menu"),
  stepper: () => nativeViews({ step: 1 }),
  value: () => nativeViews({ text: "Frankfurt" }),
  segmented: () => withStyle("pickerStyle", "segmented"),
  weekdays: () => nativeViews({ testID: "weekdays-0" }),
  date: () => nativeViews({ title: "Run at" }),
  gauge: () => viewsWithModifier("gaugeStyle"),
  button: () => nativeViews({ testID: "button" }),
  note: () => nativeViews({ text: "Changes apply on the next start." }),
};

function rowBackgrounds(): unknown[] {
  return viewsWithModifier("listRowBackground").map(
    (view) => modifierOf(view, "listRowBackground")?.["color"],
  );
}

describe("Row (iOS)", () => {
  it.each(ROW_KINDS)("renders a %s row with its own renderer", (kind) => {
    render(
      <ThemeProvider initialMode="dark">
        <Row row={sampleRow(kind)} />
      </ThemeProvider>,
    );
    expect(MARKS[kind]()).not.toHaveLength(0);
    for (const other of ROW_KINDS)
      if (other !== kind)
        expect([other, MARKS[other]().length]).toEqual([other, 0]);
  });

  it.each(ROW_KINDS.filter((kind) => kind !== "header" && kind !== "profile"))(
    "puts a grouped %s row on the card",
    (kind) => {
      render(
        <ThemeProvider initialMode="dark">
          <Row row={sampleRow(kind)} />
        </ThemeProvider>,
      );
      expect(rowBackgrounds()).toEqual([dark.card]);
    },
  );

  it.each(["header", "profile"] as const)(
    "leaves a %s row on the canvas",
    (kind) => {
      render(
        <ThemeProvider initialMode="dark">
          <Row row={sampleRow(kind)} />
        </ThemeProvider>,
      );
      expect(rowBackgrounds()).toEqual(["#00000000"]);
    },
  );
});
