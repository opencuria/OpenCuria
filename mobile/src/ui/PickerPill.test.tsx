import { fireEvent, render, screen } from "@testing-library/react-native";
import { PickerPill, type PickerPillProps } from "./PickerPill";
import { ThemeProvider, getTheme } from "./theme";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

function pill(props: Partial<PickerPillProps>) {
  render(
    <ThemeProvider initialMode="light">
      <PickerPill
        value="GPT-5"
        accessibilityLabel="Model, GPT-5"
        testID="pill"
        {...props}
      />
    </ThemeProvider>,
  );
}

describe("PickerPill", () => {
  it("shows the value with a quieter prefix and detail and opens its picker", () => {
    const onPress = jest.fn();
    pill({ prefix: "Plan · ", detail: "high", onPress, maxWidth: 160 });
    const muted = getTheme("light").mutedText;
    expect(screen.getByText("Plan · ")).toHaveStyle({ color: muted });
    expect(screen.getByText(" high")).toHaveStyle({ color: muted });
    expect(screen.getByText("GPT-5")).toHaveStyle({
      color: getTheme("light").text,
    });
    fireEvent.press(screen.getByRole("button", { name: "Model, GPT-5" }));
    expect(onPress).toHaveBeenCalled();
  });

  it("shows only the value without prefix or detail", () => {
    pill({});
    expect(screen.getByText("GPT-5")).toBeTruthy();
    expect(screen.queryByText(" high")).toBeNull();
  });

  it("opens a native menu anchored to it instead", () => {
    const onSelect = jest.fn();
    pill({
      menu: {
        title: "Branch",
        actions: [{ id: "main", title: "main" }],
        onSelect,
      },
    });
    fireEvent.press(screen.getByRole("button", { name: "Model, GPT-5" }));
    fireEvent.press(screen.getByRole("button", { name: "main" }));
    expect(onSelect).toHaveBeenCalledWith("main");
  });
});
