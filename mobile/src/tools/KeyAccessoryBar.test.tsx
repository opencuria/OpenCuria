import { fireEvent, render, screen } from "@testing-library/react-native";
import { ThemeProvider } from "../ui/theme";
import { KeyAccessoryBar } from "./KeyAccessoryBar";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

function renderBar() {
  const handlers = { onPress: jest.fn(), onDismiss: jest.fn() };
  render(
    <ThemeProvider>
      <KeyAccessoryBar
        keys={[
          { id: "esc", label: "esc", uppercase: true },
          { id: "ctrl", label: "ctrl", selected: true, uppercase: true },
          { id: "up", label: "↑" },
        ]}
        background="#000"
        foreground="#fff"
        testIDPrefix="terminal"
        {...handlers}
      />
    </ThemeProvider>,
  );
  return handlers;
}

describe("KeyAccessoryBar", () => {
  it("presses keys by id and dismisses the keyboard", () => {
    const { onPress, onDismiss } = renderBar();
    expect(screen.getByTestId("terminal-accessory")).toHaveStyle({
      backgroundColor: "#000",
    });
    fireEvent.press(screen.getByRole("button", { name: "↑" }));
    fireEvent.press(screen.getByTestId("terminal-key-esc"));
    expect(onPress.mock.calls).toEqual([["up"], ["esc"]]);
    fireEvent.press(screen.getByTestId("terminal-dismiss-keyboard"));
    expect(onDismiss).toHaveBeenCalledTimes(1);
  });

  it("marks a latched modifier and writes word labels in capitals", () => {
    renderBar();
    expect(screen.getByTestId("terminal-key-ctrl")).toBeSelected();
    expect(screen.getByTestId("terminal-key-esc")).not.toBeSelected();
    expect(screen.getByText("esc")).toHaveStyle({
      textTransform: "uppercase",
      color: "#fff",
    });
    expect(screen.getByText("↑")).toHaveStyle({ textTransform: "none" });
    expect(screen.getByText("ctrl")).not.toHaveStyle({ color: "#fff" });
  });
});
