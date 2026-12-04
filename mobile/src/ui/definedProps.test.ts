import { describe, expect, it } from "vitest";
import { definedProps } from "./definedProps";

describe("definedProps", () => {
  it("drops undefined values and keeps every other value", () => {
    expect(
      definedProps({
        testID: undefined,
        autoFocus: false,
        label: "",
        icon: null,
        size: 0,
      }),
    ).toEqual({ autoFocus: false, label: "", icon: null, size: 0 });
  });

  it("returns a new object", () => {
    const props = { testID: "row" };
    const defined = definedProps(props);
    expect(defined).toEqual(props);
    expect(defined).not.toBe(props);
  });
});
