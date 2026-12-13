import { fireEvent, render } from "@testing-library/react-native";
import { Host, Text } from "@expo/ui/jetpack-compose";
import {
  ActionMenuItem,
  type ActionMenuItemProps,
} from "./ActionMenuItem.android";
import { first, nativeViews, prop } from "./testing.fixtures";
import { ThemeProvider, getTheme } from "./theme";

const light = getTheme("light");

function item(props: Partial<ActionMenuItemProps> = {}) {
  const onSelect = jest.fn();
  render(
    <ThemeProvider initialMode="light">
      <Host>
        <ActionMenuItem
          action={{ id: "rename", title: "Rename" }}
          onSelect={onSelect}
          {...props}
        />
      </Host>
    </ThemeProvider>,
  );
  return {
    onSelect,
    entry: first(nativeViews({ enabled: expect.any(Boolean) })),
  };
}

describe("ActionMenuItem (Android)", () => {
  it("is an enabled entry in ink that reports its id", () => {
    const { onSelect, entry } = item();
    expect(entry).toHaveProp("enabled", true);
    expect(prop(entry, "elementColors")).toEqual({
      textColor: light.text,
      leadingIconColor: light.text,
      trailingIconColor: light.text,
      disabledTextColor: light.subtleText,
      disabledLeadingIconColor: light.subtleText,
      disabledTrailingIconColor: light.subtleText,
    });
    expect(nativeViews({ text: "Rename" })).toHaveLength(1);
    expect(nativeViews({ slotName: "trailingIcon" })).toHaveLength(0);
    fireEvent(entry, "itemPressed");
    expect(onSelect).toHaveBeenCalledWith("rename");
  });

  it("draws a destructive entry in red", () => {
    const { entry } = item({
      action: { id: "delete", title: "Delete", destructive: true },
    });
    expect(prop(entry, "elementColors")).toMatchObject({
      textColor: light.danger,
      trailingIconColor: light.danger,
      disabledTextColor: light.subtleText,
    });
  });

  it("disables an unavailable entry", () => {
    const { entry } = item({
      action: { id: "rename", title: "Rename", disabled: true },
    });
    expect(entry).toHaveProp("enabled", false);
  });

  it("shows a styled label and a trailing icon in place of the plain title", () => {
    item({
      label: <Text style={{ fontWeight: "700" }}>Rename chat</Text>,
      trailingIcon: <Text>✓</Text>,
    });
    expect(nativeViews({ text: "Rename" })).toHaveLength(0);
    expect(first(nativeViews({ text: "Rename chat" }))).toHaveProp(
      "fontWeight",
      "700",
    );
    expect(nativeViews({ slotName: "trailingIcon" })).toHaveLength(1);
    expect(nativeViews({ text: "✓" })).toHaveLength(1);
  });
});
