import { fireEvent, render } from "@testing-library/react-native";
import { MenuActionButton } from "./MenuActionButton.ios";
import type { NativeMenuAction } from "./NativeMenu";
import { first, modifierOf, nativeViews, prop } from "./testing.fixtures";

function entry(action: Partial<NativeMenuAction>, marksSelection?: boolean) {
  const onSelect = jest.fn();
  render(
    <MenuActionButton
      action={{ id: "name", title: "By name", ...action }}
      onSelect={onSelect}
      {...(marksSelection === undefined ? {} : { marksSelection })}
    />,
  );
  return { onSelect, button: first(nativeViews({ label: "By name" })) };
}

describe("MenuActionButton (iOS)", () => {
  it("reports its id when chosen and shows its symbol", () => {
    const { onSelect, button } = entry({ symbol: "textformat" });
    expect(button).toHaveProp("systemImage", "textformat");
    expect(prop(button, "role")).toBeUndefined();
    expect(modifierOf(button, "disabled")).toMatchObject({ disabled: false });
    fireEvent(button, "buttonPress");
    expect(onSelect).toHaveBeenCalledWith("name");
  });

  it("checks a selected entry of a menu that marks the selection", () => {
    const { button } = entry({ symbol: "textformat", selected: true }, true);
    expect(button).toHaveProp("systemImage", "checkmark");
  });

  it("keeps the symbol of an unselected entry of such a menu", () => {
    const { button } = entry({ symbol: "textformat", selected: false }, true);
    expect(button).toHaveProp("systemImage", "textformat");
  });

  it("keeps the symbol of a selected entry when the menu marks nothing", () => {
    const { button } = entry({ symbol: "textformat", selected: true });
    expect(button).toHaveProp("systemImage", "textformat");
  });

  it("has no image without a symbol, even when selected elsewhere", () => {
    const { button } = entry({ selected: true });
    expect(prop(button, "systemImage")).toBeUndefined();
  });

  it("marks destructive entries and disables unavailable ones", () => {
    const { button } = entry({ destructive: true, disabled: true });
    expect(button).toHaveProp("role", "destructive");
    expect(modifierOf(button, "disabled")).toMatchObject({ disabled: true });
  });
});
