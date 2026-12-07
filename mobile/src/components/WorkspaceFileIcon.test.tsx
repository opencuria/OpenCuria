import { render, screen } from "@testing-library/react-native";
import { FILE_ICON_SVGS } from "./fileIconSvgs.generated";
import { WorkspaceFileIcon } from "./WorkspaceFileIcon";

// The drawing is a View that carries the SVG it was given.
jest.mock("react-native-svg", () => {
  const React = require("react") as typeof import("react");
  const { View } = require("react-native") as typeof import("react-native");
  return {
    SvgXml: (props: { xml: string; width: number; height: number }) =>
      React.createElement(View, { ...props, testID: "file-icon" }),
  };
});

const icon = () =>
  screen.getByTestId("file-icon", { includeHiddenElements: true });

describe("WorkspaceFileIcon", () => {
  it("draws the icon of a file's type at the default size", () => {
    render(<WorkspaceFileIcon path="src/app.ts" />);
    expect(icon()).toHaveProp("xml", FILE_ICON_SVGS["typescript"]);
    expect(icon()).toHaveProp("width", 16);
    expect(icon()).toHaveProp("height", 16);
  });

  it("draws a known folder closed or open", () => {
    render(<WorkspaceFileIcon path="app/src" kind="directory" size={20} />);
    expect(icon()).toHaveProp("xml", FILE_ICON_SVGS["folder-src"]);
    expect(icon()).toHaveProp("width", 20);
    screen.unmount();
    render(<WorkspaceFileIcon path="app/src" kind="directory" expanded />);
    expect(icon()).toHaveProp("xml", FILE_ICON_SVGS["folder-src-open"]);
  });

  it("falls back to the generic file icon for unknown types", () => {
    render(<WorkspaceFileIcon path="notes.unknownext" />);
    expect(icon()).toHaveProp("xml", FILE_ICON_SVGS["file"]);
  });

  it("stays hidden from accessibility", () => {
    render(<WorkspaceFileIcon path="README.md" />);
    expect(icon()).toHaveProp("accessibilityElementsHidden", true);
    expect(icon()).toHaveProp("importantForAccessibility", "no");
  });
});
