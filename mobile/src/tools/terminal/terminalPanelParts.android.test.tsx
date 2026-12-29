import { fireEvent, render, screen } from "@testing-library/react-native";
import { first, modifierOf, nativeViews } from "../../ui/testing.fixtures";
import { ThemeProvider } from "../../ui/theme";
import { ShellEnded } from "./terminalPanelParts";

// The app's tests replace these controls; this one renders Expo UI's views.
jest.unmock("../../ui/controls");

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

describe("ShellEnded (Android)", () => {
  it("shows its button as wide as the label beside the text", () => {
    const onStart = jest.fn();
    render(
      <ThemeProvider>
        <ShellEnded bottomInset={20} onStart={onStart} />
      </ThemeProvider>,
    );
    expect(screen.getByText("Shell ended")).toBeTruthy();
    // A button that takes the width it is given gets none in this row.
    const host = first(nativeViews({ matchContentsHorizontal: true }));
    const button = first(
      nativeViews({ onButtonPressed: expect.any(Function) }),
    );
    expect(host).toContainElement(button);
    expect(modifierOf(button, "fillMaxWidth")).toBeUndefined();
    fireEvent(button, "buttonPressed");
    expect(onStart).toHaveBeenCalledTimes(1);
  });
});
