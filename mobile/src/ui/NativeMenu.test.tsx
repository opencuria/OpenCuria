import { Text } from "react-native";
import { fireEvent, render, screen } from "@testing-library/react-native";
import { NativeMenu, type NativeMenuAction } from "./NativeMenu";
import { field, first, nativeViews, prop } from "./testing.fixtures";
import { ThemeProvider } from "./theme";

// The app's tests replace the native menu; this one renders the menu view.
jest.unmock("./NativeMenu");

const ACTIONS: NativeMenuAction[] = [
  { id: "rename", title: "Rename", symbol: "pencil", subtitle: "Shown name" },
  { id: "pin", title: "Pin", selected: true },
  { id: "mute", title: "Mute", selected: false },
  { id: "delete", title: "Delete", destructive: true, disabled: true },
];

function menu(props: Partial<React.ComponentProps<typeof NativeMenu>> = {}) {
  const onSelect = jest.fn();
  render(
    <ThemeProvider initialMode="dark">
      <NativeMenu
        label="Chat"
        actions={ACTIONS}
        onSelect={onSelect}
        style={{ margin: 4 }}
        testID="chat-menu"
        {...props}
      >
        <Text>More</Text>
      </NativeMenu>
    </ThemeProvider>,
  );
  return { onSelect, view: first(nativeViews({ title: "Chat" })) };
}

describe("NativeMenu (iOS)", () => {
  it("anchors a titled menu in the theme's scheme on its trigger", () => {
    const { view } = menu();
    expect(view.props).toMatchObject({
      testID: "chat-menu",
      themeVariant: "dark",
      shouldOpenOnLongPress: false,
      style: { margin: 4 },
    });
    const trigger = screen.getByRole("button", { name: "Chat" });
    expect(trigger).toHaveTextContent("More");
  });

  it("lists actions with subtitles, symbols, check states and attributes", () => {
    const { view } = menu();
    expect(prop(view, "actions")).toEqual([
      expect.objectContaining({
        id: "rename",
        title: "Rename",
        subtitle: "Shown name",
        image: "pencil",
        attributes: {},
      }),
      expect.objectContaining({ id: "pin", title: "Pin", state: "on" }),
      expect.objectContaining({ id: "mute", title: "Mute", state: "off" }),
      expect.objectContaining({
        id: "delete",
        title: "Delete",
        attributes: { destructive: true, disabled: true },
      }),
    ]);
    // An action without a selection shows no check state at all.
    expect(field(prop(view, "actions"), "0")).not.toHaveProperty("state");
  });

  it("reports the chosen action", () => {
    const { onSelect, view } = menu();
    fireEvent(view, "pressAction", { nativeEvent: { event: "pin" } });
    expect(onSelect).toHaveBeenCalledWith("pin");
  });

  it("opens on long press and speaks a longer label when given", () => {
    const { view } = menu({
      longPress: true,
      accessibilityLabel: "Chat actions",
    });
    expect(view).toHaveProp("shouldOpenOnLongPress", true);
    expect(screen.getByRole("button", { name: "Chat actions" })).toBeTruthy();
  });
});
