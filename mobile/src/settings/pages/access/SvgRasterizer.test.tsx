import { act, fireEvent, render, screen } from "@testing-library/react-native";
import { SvgRasterizer } from "./SvgRasterizer";
import { rasterizeSvg } from "./svgRaster";

jest.mock("react-native-svg", () => ({
  SvgXml: ({
    xml,
    onError,
    override,
  }: {
    xml: string;
    onError: () => void;
    override: { ref: { current: unknown } };
  }) => {
    if (xml.includes("broken")) onError();
    else if (!xml.includes("detached"))
      override.ref.current = {
        toDataURL: (callback: (png: string) => void) => {
          callback(xml.includes("blank") ? "" : "cG5n");
        },
      };
    return null;
  },
}));

async function layout(): Promise<void> {
  await act(async () => {
    fireEvent(screen.getByTestId("svg-rasterizer"), "layout", {
      nativeEvent: { layout: { width: 96, height: 96, x: 0, y: 0 } },
    });
    await Promise.resolve();
  });
}

describe("SvgRasterizer", () => {
  it("draws queued SVGs one after another into PNGs", async () => {
    render(<SvgRasterizer />);
    expect(screen.queryByTestId("svg-rasterizer")).toBeNull();

    let first: Promise<string | null> = Promise.resolve(null);
    let second: Promise<string | null> = Promise.resolve(null);
    await act(async () => {
      first = rasterizeSvg("<svg id='logo'/>", 96);
      second = rasterizeSvg("<svg id='blank'/>", 96);
      await Promise.resolve();
    });
    await layout();
    expect(await first).toBe("cG5n");
    await layout();
    expect(await second).toBeNull();
    expect(screen.queryByTestId("svg-rasterizer")).toBeNull();
  });

  it("answers null for markup that does not draw", async () => {
    render(<SvgRasterizer />);
    let broken: Promise<string | null> = Promise.resolve("x");
    await act(async () => {
      broken = rasterizeSvg("<svg id='broken'/>", 96);
      await Promise.resolve();
    });
    expect(await broken).toBeNull();

    let detached: Promise<string | null> = Promise.resolve("x");
    await act(async () => {
      detached = rasterizeSvg("<svg id='detached'/>", 96);
      await Promise.resolve();
    });
    await layout();
    expect(await detached).toBeNull();
  });
});
