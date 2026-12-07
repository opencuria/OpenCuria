import { StyleSheet } from "react-native";
import {
  controlContentStyle,
  controlLayout,
  hugsContent,
} from "./controlLayout";

describe("controlLayout", () => {
  it("keeps only the caller's layout from a nested style", () => {
    const styles = StyleSheet.create({ base: { margin: 4, color: "red" } });
    expect(
      controlLayout([
        styles.base,
        { flex: 1, padding: 8, backgroundColor: "blue", zIndex: 2 },
      ]),
    ).toEqual({ margin: 4, flex: 1, zIndex: 2 });
  });

  it("resolves a press-state style at rest", () => {
    expect(
      controlLayout(({ pressed }) => ({
        width: pressed ? 10 : 20,
        opacity: 0.5,
      })),
    ).toEqual({ width: 20 });
  });

  it("gives an empty layout without a style", () => {
    expect(controlLayout(undefined)).toEqual({});
    expect(controlLayout(null)).toEqual({});
    expect(controlLayout(() => null)).toEqual({});
  });
});

describe("hugsContent", () => {
  it("is true when the caller aligns the control without giving it a width", () => {
    expect(hugsContent({ alignSelf: "center" })).toBe(true);
    expect(hugsContent({ alignSelf: "flex-start", height: 40 })).toBe(true);
  });

  it("is false for stretched, sized or flexible controls", () => {
    expect(hugsContent({})).toBe(false);
    expect(hugsContent({ alignSelf: "stretch" })).toBe(false);
    expect(hugsContent({ alignSelf: "center", width: 120 })).toBe(false);
    expect(hugsContent({ alignSelf: "center", flex: 1 })).toBe(false);
    expect(hugsContent({ alignSelf: "center", flexGrow: 1 })).toBe(false);
  });
});

describe("controlContentStyle", () => {
  it("leaves placement to the host but keeps paint and sizes for the label", () => {
    expect(
      controlContentStyle({
        margin: 4,
        position: "absolute",
        width: 100,
        maxHeight: 40,
        padding: 8,
        backgroundColor: "blue",
      }),
    ).toEqual({
      width: 100,
      maxHeight: 40,
      padding: 8,
      backgroundColor: "blue",
    });
  });
});
