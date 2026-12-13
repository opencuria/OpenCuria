import { Text } from "react-native";
import { render, screen } from "@testing-library/react-native";
import { highlightedTokens } from "./HighlightedTokens";

describe("highlightedTokens", () => {
  it("returns nothing without tokens, so callers show the plain line", () => {
    expect(highlightedTokens(undefined, "#000", (text) => text)).toBeNull();
    expect(highlightedTokens([], "#000", (text) => text)).toBeNull();
  });

  it("styles each token by its color and bold or italic flags", () => {
    const nodes = highlightedTokens(
      [
        { content: "const", color: "#f00", fontStyle: 2 },
        { content: " x", color: null, fontStyle: null },
        { content: "// note", color: "#0f0", fontStyle: 3 },
        { content: "it", color: null, fontStyle: 1 },
      ],
      "#111",
      (text) => text.replaceAll(" ", "·"),
    );
    render(<Text>{nodes}</Text>);
    expect(screen.getByText("const")).toHaveStyle({
      color: "#f00",
      fontWeight: "700",
      fontStyle: "normal",
    });
    expect(screen.getByText("·x")).toHaveStyle({
      color: "#111",
      fontWeight: "400",
    });
    expect(screen.getByText("//·note")).toHaveStyle({
      fontWeight: "700",
      fontStyle: "italic",
    });
    expect(screen.getByText("it")).toHaveStyle({
      fontWeight: "400",
      fontStyle: "italic",
    });
  });
});
