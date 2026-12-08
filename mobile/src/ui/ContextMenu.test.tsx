import { Text } from "react-native";
import { fireEvent, render, screen } from "@testing-library/react-native";
import type { NativeContextMenuProps } from "./ContextMenu.types";
import { NativeContextMenu } from "./ContextMenu";
import { field, first, nativeViews, prop } from "./testing.fixtures";
import { ThemeProvider, getTheme } from "./theme";

// The app's tests replace the native menu; this one renders Expo UI's views.
jest.unmock("./ContextMenu");

function menu(props: Partial<NativeContextMenuProps> = {}) {
  const onSelect = jest.fn();
  render(
    <ThemeProvider initialMode="dark">
      <NativeContextMenu
        label="Message"
        actions={[
          { id: "copy", title: "Copy", symbol: "doc.on.doc" },
          { id: "edit", title: "Edit", disabled: true },
          { id: "delete", title: "Delete", destructive: true },
        ]}
        onSelect={onSelect}
        {...props}
      >
        {() => <Text>Bubble</Text>}
      </NativeContextMenu>
    </ThemeProvider>,
  );
  return onSelect;
}

/** The native views that carry a content shape modifier. */
function shapedViews() {
  return screen.UNSAFE_root.findAll(
    (node) =>
      typeof node.type === "string" &&
      JSON.stringify(field(node.props, "modifiers") ?? null).includes(
        "contentShape",
      ),
  );
}

describe("NativeContextMenu", () => {
  it("lists its actions under its label and reports the chosen one", () => {
    const onSelect = menu();
    expect(screen.getByText("Bubble")).toBeTruthy();
    expect(nativeViews({ title: "Message" })).toHaveLength(1);
    const copy = first(nativeViews({ label: "Copy" }));
    expect(copy).toHaveProp("systemImage", "doc.on.doc");
    fireEvent(copy, "buttonPress");
    expect(onSelect).toHaveBeenCalledWith("copy");
    expect(first(nativeViews({ label: "Edit" }))).toHaveProp("modifiers", [
      { $type: "disabled", disabled: true },
    ]);
    expect(first(nativeViews({ label: "Delete" }))).toHaveProp(
      "role",
      "destructive",
    );
    expect(first(nativeViews({ label: "Copy" }))).not.toHaveProp("role");
  });

  it("spans its row in the theme's scheme and ink", () => {
    menu();
    const dark = getTheme("dark");
    const [host] = nativeViews({ ignoreSafeArea: "all" });
    expect(host).toHaveProp("style", { width: "100%" });
    expect(host).toHaveProp("matchContentsVertical", true);
    expect(host).toHaveProp("colorScheme", "dark");
    expect(host).toHaveProp("seedColor", dark.primary);
  });

  it("fits its content when asked", () => {
    menu({ fitContent: true });
    const [host] = nativeViews({ ignoreSafeArea: "all" });
    expect(host && prop(host, "style")).toBeUndefined();
    expect(host).toHaveProp("matchContentsHorizontal", true);
  });

  it("lifts a rounded preview of its content", () => {
    menu({ previewRadius: 24 });
    const shaped = shapedViews();
    expect(shaped).toHaveLength(1);
    expect(prop(first(shaped), "modifiers")).toEqual([
      {
        $type: "contentShape",
        cornerRadius: 24,
        shape: "roundedRectangle",
        kind: ["contextMenuPreview"],
      },
    ]);
  });

  it("lifts its content as it is without a preview radius", () => {
    menu();
    expect(shapedViews()).toHaveLength(0);
  });
});
