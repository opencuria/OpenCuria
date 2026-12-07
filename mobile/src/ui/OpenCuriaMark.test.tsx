import { render } from "@testing-library/react-native";
import { View } from "react-native";
import { OpenCuriaMark } from "./OpenCuriaMark";
import { ThemeProvider, getTheme } from "./theme";

type Fixtures = typeof import("./testing.fixtures");

jest.mock("react-native-svg", () =>
  jest.requireActual<Fixtures>("./testing.fixtures").svgShapes(),
);

function mark(scheme: "light" | "dark", size?: number) {
  const view = render(
    <ThemeProvider initialMode={scheme}>
      <OpenCuriaMark {...(size === undefined ? {} : { size })} />
    </ThemeProvider>,
  );
  const [svg, ...facets] = view.UNSAFE_getAllByType(View);
  return { svg, facets };
}

describe("OpenCuriaMark", () => {
  it("draws six facets in the theme's text and brand colors", () => {
    const theme = getTheme("dark");
    const { svg, facets } = mark("dark");
    expect(svg?.props).toMatchObject({ width: 32, height: 32 });
    expect(facets).toHaveLength(6);
    expect(facets.map((facet) => facet.props["fill"] as unknown)).toEqual([
      theme.text,
      theme.text,
      theme.brand,
      theme.brand,
      theme.text,
      theme.text,
    ]);
  });

  it("scales to the given size and follows the light theme", () => {
    const { svg, facets } = mark("light", 64);
    expect(svg?.props).toMatchObject({ width: 64, height: 64 });
    expect(facets[2]?.props["fill"]).toBe(getTheme("light").brand);
  });
});
