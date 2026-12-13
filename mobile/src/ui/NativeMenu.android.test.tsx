import { Text, UIManager } from "react-native";
import { fireEvent, render, screen } from "@testing-library/react-native";
import { NativeMenu, type NativeMenuAction } from "./NativeMenu";
import { field, first, nativeViews, prop } from "./testing.fixtures";
import { ThemeProvider } from "./theme";

// The app's tests replace the native menu; this one renders the menu view.
jest.unmock("./NativeMenu");

const ACTIONS: NativeMenuAction[] = [
  { id: "rename", title: "Rename", symbol: "pencil", subtitle: "Shown name" },
  { id: "pin", title: "Pin", selected: true },
];

function menu() {
  const onSelect = jest.fn();
  render(
    <ThemeProvider initialMode="light">
      <NativeMenu
        label="Chat"
        actions={ACTIONS}
        onSelect={onSelect}
        style={{ margin: 4 }}
      >
        <Text>More</Text>
      </NativeMenu>
    </ThemeProvider>,
  );
  return { onSelect, view: first(nativeViews({ title: "Chat" })) };
}

describe("NativeMenu (Android)", () => {
  it("lays the popup's anchor over its content, which only it can touch", () => {
    const { view } = menu();
    const content = first(
      nativeViews({ importantForAccessibility: "no-hide-descendants" }),
    );
    expect(content).toHaveProp("pointerEvents", "none");
    expect(content).toHaveTextContent("More");
    expect(first(nativeViews({ collapsable: false }))).toHaveProp("style", {
      margin: 4,
    });
    expect(view.props).toMatchObject({
      themeVariant: "light",
      style: { position: "absolute", left: 0, right: 0, top: 0, bottom: 0 },
    });
    const trigger = screen.getByRole("button", { name: "Chat" });
    expect(trigger).toHaveStyle({ flex: 1 });
    expect(trigger).not.toHaveTextContent("More");
  });

  it("joins a subtitle into the title and drops symbols", () => {
    const { view } = menu();
    expect(prop(view, "actions")).toEqual([
      expect.objectContaining({ id: "rename", title: "Rename · Shown name" }),
      expect.objectContaining({ id: "pin", title: "Pin", state: "on" }),
    ]);
    const rename = field(prop(view, "actions"), "0");
    expect(rename).not.toHaveProperty("subtitle");
    expect(rename).not.toHaveProperty("image");
  });

  it("opens the popup from the accessibility action", () => {
    jest
      .spyOn(UIManager, "getViewManagerConfig")
      .mockReturnValue({ Commands: { show: 7 } });
    const dispatch = jest
      .spyOn(UIManager, "dispatchViewManagerCommand")
      .mockImplementation(() => undefined);
    menu();
    fireEvent(
      screen.getByRole("button", { name: "Chat" }),
      "accessibilityAction",
      {
        nativeEvent: { actionName: "activate" },
      },
    );
    expect(dispatch).toHaveBeenCalledWith(expect.anything(), 7, undefined);
  });

  it("reports the chosen action", () => {
    const { onSelect, view } = menu();
    fireEvent(view, "pressAction", { nativeEvent: { event: "rename" } });
    expect(onSelect).toHaveBeenCalledWith("rename");
  });
});
