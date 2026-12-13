import { StyleSheet, Text } from "react-native";
import { render, screen } from "@testing-library/react-native";
import {
  ComposerSheetPeek,
  ComposerSheetSurface,
  ComposerSurface,
  composerSheetsFloat,
} from "./ComposerSurface";
import { first, nativeViews } from "./testing.fixtures";
import { ThemeProvider, getTheme } from "./theme";

// The app's tests replace the surface; this one renders Expo UI's views.
jest.unmock("./ComposerSurface");

const light = getTheme("light");

function show(element: React.ReactElement) {
  render(<ThemeProvider initialMode="light">{element}</ThemeProvider>);
}

/** The Material surface drawn behind the content (a Compose Surface). */
function material() {
  return first(nativeViews({ tonalElevation: expect.any(Number) }));
}

describe("ComposerSurface (Android)", () => {
  it("runs sheets under the composer instead of floating them", () => {
    expect(composerSheetsFloat).toBe(false);
  });

  it("draws a rounded Material container behind the padded editor", () => {
    show(
      <ComposerSurface>
        <Text>Draft</Text>
      </ComposerSurface>,
    );
    const host = first(nativeViews({ seedColor: light.seed }));
    expect(host.props).toMatchObject({
      pointerEvents: "none",
      colorScheme: "light",
    });
    expect(material().props).toMatchObject({
      color: light.surfaceMuted,
      tonalElevation: 3,
      shape: {
        cornerRadii: {
          topStart: 28,
          topEnd: 28,
          bottomStart: 28,
          bottomEnd: 28,
        },
      },
    });
    expect(screen.getByText("Draft").parent?.parent).toHaveStyle({
      padding: 6,
    });
  });

  it("gives sheets a raised, bordered surface with square lower corners", () => {
    show(
      <ComposerSheetSurface style={{ marginBottom: 8 }}>
        <Text>Sheet</Text>
      </ComposerSheetSurface>,
    );
    expect(material().props).toMatchObject({
      color: light.raised,
      tonalElevation: 1,
      shadowElevation: 3,
      border: { width: StyleSheet.hairlineWidth, color: light.border },
      shape: {
        cornerRadii: { topStart: 22, topEnd: 22, bottomStart: 0, bottomEnd: 0 },
      },
    });
    expect(
      first(nativeViews({ style: { marginBottom: 8 } })),
    ).toHaveTextContent("Sheet");
  });

  it("shows a waiting sheet's top edge as a plain view", () => {
    show(<ComposerSheetPeek style={{ height: 8 }} />);
    expect(nativeViews({ tonalElevation: expect.any(Number) })).toHaveLength(0);
    const [peek] = nativeViews({
      style: expect.arrayContaining([{ height: 8 }]),
    });
    expect(peek).toHaveStyle({
      borderTopLeftRadius: 20,
      backgroundColor: light.surfaceMuted,
      borderColor: light.border,
      height: 8,
    });
  });
});
