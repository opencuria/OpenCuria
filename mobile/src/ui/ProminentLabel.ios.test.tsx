import { render } from "@testing-library/react-native";
import { ProminentLabel } from "./ProminentLabel.ios";
import { first, modifierOf, nativeViews } from "./testing.fixtures";
import { ThemeProvider, getTheme } from "./theme";

const dark = getTheme("dark");

function label(props: { symbol?: "plus"; enabled?: boolean } = {}) {
  render(
    <ThemeProvider initialMode="dark">
      <ProminentLabel title="Create workspace" {...props} />
    </ThemeProvider>,
  );
  return {
    text: first(nativeViews({ text: "Create workspace" })),
    images: nativeViews({ systemName: "plus" }),
  };
}

describe("ProminentLabel (iOS)", () => {
  it("draws an enabled title in the ink's foreground on one semibold line", () => {
    const { text, images } = label();
    expect(modifierOf(text, "foregroundStyle")).toMatchObject({
      style: { color: dark.primaryForeground },
    });
    expect(modifierOf(text, "lineLimit")).toMatchObject({ limit: 1 });
    expect(modifierOf(text, "font")).toMatchObject({
      textStyle: "body",
      weight: "semibold",
    });
    expect(images).toHaveLength(0);
  });

  it("leads with its symbol in the same color", () => {
    const { images } = label({ symbol: "plus" });
    const image = first(images);
    expect(modifierOf(image, "foregroundStyle")).toMatchObject({
      style: { color: dark.primaryForeground },
    });
    expect(modifierOf(image, "font")).toMatchObject({ weight: "semibold" });
  });

  it("leaves a disabled label to the system's dimmed color", () => {
    const { text, images } = label({ symbol: "plus", enabled: false });
    expect(modifierOf(text, "foregroundStyle")).toBeUndefined();
    expect(modifierOf(first(images), "foregroundStyle")).toBeUndefined();
    expect(modifierOf(text, "lineLimit")).toBeDefined();
  });
});
