import type { ReactNode } from "react";
import { Text } from "react-native";
import { render, screen } from "@testing-library/react-native";
import { FieldGroup } from "./FieldGroup";
import { ThemeProvider, getTheme, type ColorScheme } from "./theme";

/** Renders the group and counts its separators, the views in the separator color. */
function group(scheme: ColorScheme, children: ReactNode) {
  const view = render(
    <ThemeProvider initialMode={scheme}>
      <FieldGroup>{children}</FieldGroup>
    </ThemeProvider>,
  );
  const color = getTheme(scheme).separator;
  return view.UNSAFE_root.findAll(
    (node) =>
      typeof node.type === "string" &&
      JSON.stringify(node.props["style"] ?? null).includes(color),
  ).length;
}

describe("FieldGroup", () => {
  it("separates its fields with hairlines, skipping what is not a field", () => {
    const separators = group("light", [
      <Text key="name">Name</Text>,
      false,
      null,
      // Loose text is no field either.
      " ",
      <Text key="email">Email</Text>,
      <Text key="server">Server</Text>,
    ]);
    expect(screen.getByText("Server")).toBeTruthy();
    expect(separators).toBe(2);
  });

  it("draws no separator above a single field", () => {
    expect(group("dark", <Text>Only</Text>)).toBe(0);
  });
});
