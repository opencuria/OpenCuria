import { render } from "@testing-library/react-native";
import { Host } from "@expo/ui/jetpack-compose";
import { SegmentedChoiceRow } from "./SegmentedChoiceRow.android";
import {
  fireComposeModifierEvent,
  first,
  modifierOf,
  nativeViews,
  viewsWithModifier,
} from "./testing.fixtures";
import { ThemeProvider, getTheme } from "./theme";

const dark = getTheme("dark");

type RowProps = React.ComponentProps<typeof SegmentedChoiceRow>;

/** The row inside a Compose host, as a form row renders it. */
function row(props: Partial<RowProps> = {}) {
  const onChange = jest.fn();
  render(
    <ThemeProvider initialMode="dark">
      <Host>
        <SegmentedChoiceRow
          label="Repeat"
          value="weekly"
          options={[
            { value: "daily", label: "Day", accessibilityLabel: "Daily" },
            { value: "weekly", label: "Week" },
            { value: "monthly", label: "Month" },
          ]}
          onChange={onChange}
          {...props}
        />
      </Host>
    </ThemeProvider>,
  );
  const group = first(viewsWithModifier("selectableGroup"));
  return { onChange, group, segments: viewsWithModifier("weight") };
}

describe("SegmentedChoiceRow (Android)", () => {
  it("lays the segments in one 40 dp track, the chosen one raised", () => {
    const { group, segments } = row();
    expect(modifierOf(group, "height")).toMatchObject({ height: 40 });
    expect(modifierOf(group, "background")).toMatchObject({
      color: dark.controlFill,
    });
    expect(modifierOf(group, "testID")).toBeUndefined();
    expect(segments).toHaveLength(3);
    expect(
      segments.map((segment) => modifierOf(segment, "background")?.["color"]),
    ).toEqual(["#00000000", dark.raised, "#00000000"]);
    expect(
      segments.map(
        (segment) => modifierOf(segment, "dropShadow") !== undefined,
      ),
    ).toEqual([false, true, false]);
  });

  it("speaks the full name of an abbreviated segment", () => {
    const { segments } = row();
    expect(
      segments.map(
        (segment) => modifierOf(segment, "semantics")?.["contentDescription"],
      ),
    ).toEqual(["Daily", "Week", "Month"]);
  });

  it("sets the chosen label in ink and bold, the others muted", () => {
    row();
    expect(first(nativeViews({ text: "Week" })).props).toMatchObject({
      color: dark.text,
      fontWeight: "600",
      maxLines: 1,
      softWrap: false,
      overflow: "ellipsis",
    });
    expect(first(nativeViews({ text: "Day" })).props).toMatchObject({
      color: dark.mutedText,
      fontWeight: "500",
    });
  });

  it("reports another segment and ignores the chosen one", () => {
    const { segments, onChange } = row();
    const [daily, weekly] = segments;
    if (!daily || !weekly) throw new Error("Three segments expected.");
    expect(modifierOf(weekly, "selectable")).toMatchObject({
      selected: true,
      role: "radioButton",
    });
    fireComposeModifierEvent(weekly, "selectable");
    expect(onChange).not.toHaveBeenCalled();
    fireComposeModifierEvent(daily, "selectable");
    expect(onChange).toHaveBeenCalledWith("daily");
  });

  it("takes no choice and dims every label while disabled", () => {
    const { segments } = row({ disabled: true });
    expect(viewsWithModifier("selectable")).toHaveLength(0);
    expect(segments).toHaveLength(3);
    for (const label of ["Day", "Week", "Month"])
      expect(first(nativeViews({ text: label }))).toHaveProp(
        "color",
        dark.subtleText,
      );
  });

  it("carries the caller's test id on the track", () => {
    const { group } = row({ testID: "repeat" });
    expect(modifierOf(group, "testID")).toMatchObject({ testID: "repeat" });
  });
});
