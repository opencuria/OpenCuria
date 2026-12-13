import { StyleSheet, Text, View } from "react-native";
import { render, screen } from "@testing-library/react-native";
import {
  ComposerSheetPeek,
  ComposerSheetSurface,
  ComposerSurface,
  composerSheetsFloat,
} from "./ComposerSurface";
import type { GlassSurfaceProps } from "./GlassSurface";
import { ThemeProvider, getTheme } from "./theme";

// The app's tests replace the surface; this one checks the glass and opaque
// looks it asks GlassSurface for (GlassSurface.test covers drawing them).
jest.unmock("./ComposerSurface");
const mockGlass = jest.fn<undefined, [GlassSurfaceProps]>();
jest.mock("./GlassSurface", () => ({
  GLASS_AVAILABLE: true,
  GlassSurface: (props: GlassSurfaceProps) => {
    mockGlass(props);
    return props.children;
  },
}));

const dark = getTheme("dark");

function surface(element: React.ReactElement) {
  mockGlass.mockClear();
  render(<ThemeProvider initialMode="dark">{element}</ThemeProvider>);
  const props = mockGlass.mock.lastCall?.[0];
  if (!props) throw new Error("No glass surface.");
  return {
    props,
    glass: StyleSheet.flatten(props.glassStyle),
    opaque: StyleSheet.flatten(props.opaqueStyle),
  };
}

describe("ComposerSurface (iOS)", () => {
  it("floats the sheet stack as its own card where glass exists", () => {
    expect(composerSheetsFloat).toBe(true);
  });

  it("is interactive glass in adaptive ink, opaque and clipped without glass", () => {
    const { props, glass, opaque } = surface(
      <ComposerSurface>
        <Text>Draft</Text>
      </ComposerSurface>,
    );
    expect(screen.getByText("Draft")).toBeTruthy();
    expect(props).toMatchObject({ interactive: true, adaptiveInk: true });
    expect(glass).toEqual({
      borderRadius: 28,
      borderCurve: "continuous",
      padding: 6,
    });
    expect(opaque).toEqual({
      borderRadius: 28,
      borderCurve: "continuous",
      padding: 6,
      overflow: "hidden",
      backgroundColor: dark.surfaceMuted,
    });
  });

  it("rounds a glass sheet card all around and runs an opaque one into the composer", () => {
    const { props, glass, opaque } = surface(
      <ComposerSheetSurface style={{ marginBottom: 8 }}>
        <View />
      </ComposerSheetSurface>,
    );
    expect(props).toMatchObject({ interactive: true });
    expect(props.adaptiveInk).toBeUndefined();
    expect(glass).toEqual({
      borderRadius: 28,
      borderCurve: "continuous",
      marginBottom: 8,
    });
    expect(opaque).toMatchObject({
      borderTopLeftRadius: 22,
      borderTopRightRadius: 22,
      borderBottomWidth: 0,
      backgroundColor: dark.raised,
      borderColor: dark.border,
      marginBottom: 8,
    });
    expect(opaque).not.toHaveProperty("borderRadius");
  });

  it("shows a waiting sheet's top edge, not interactive", () => {
    const { props, glass, opaque } = surface(
      <ComposerSheetPeek style={{ height: 8 }} />,
    );
    expect(props.interactive).toBeUndefined();
    expect(glass).toEqual({
      borderTopLeftRadius: 20,
      borderTopRightRadius: 20,
      borderCurve: "continuous",
      height: 8,
    });
    expect(opaque).toMatchObject({
      borderTopLeftRadius: 20,
      borderBottomWidth: 0,
      backgroundColor: dark.surfaceMuted,
      borderColor: dark.border,
      height: 8,
    });
  });
});
