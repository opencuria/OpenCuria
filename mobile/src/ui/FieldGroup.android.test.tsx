import { Text } from "react-native";
import { render, screen, within } from "@testing-library/react-native";
import { FieldGroup } from "./FieldGroup";
import { first, nativeViews } from "./testing.fixtures";
import { ThemeProvider, getTheme } from "./theme";

describe("FieldGroup (Android)", () => {
  it("stacks its outlined fields 12 dp apart, without a card or hairlines", () => {
    render(
      <ThemeProvider initialMode="light">
        <FieldGroup>
          <Text>Name</Text>
          <Text>Email</Text>
        </FieldGroup>
      </ThemeProvider>,
    );
    const group = first(nativeViews({ style: { gap: 12 } }));
    expect(within(group).getByText("Name")).toBeTruthy();
    expect(within(group).getByText("Email")).toBeTruthy();
    const { card, separator } = getTheme("light");
    for (const color of [card, separator])
      expect(
        screen.UNSAFE_root.findAll(
          (node) =>
            typeof node.type === "string" &&
            JSON.stringify(node.props["style"] ?? null).includes(color),
        ),
      ).toHaveLength(0);
  });
});
