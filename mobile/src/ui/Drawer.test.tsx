import { fireEvent, screen } from "@testing-library/react-native";
import { renderDrawer, subagent } from "./Drawer.fixtures";
import { field, first, nativeViews, prop, records } from "./testing.fixtures";

// iPhone: the slide drawer around a native stack. Drawer.ipad.test.tsx
// covers the split view. The app's tests replace the drawer.
jest.unmock("./Drawer");
jest.unmock("./NativeScreen");

/** The chat's native bar (its header config, titled "" outside subagents). */
function bar() {
  return first(nativeViews({ headerLeftBarButtonItems: expect.any(Array) }));
}

function items(side: "Left" | "Right"): Record<string, unknown>[] {
  return records(prop(bar(), `header${side}BarButtonItems`));
}

function press(side: "Left" | "Right", title: string) {
  const item = items(side).find((entry) => entry["title"] === title);
  fireEvent(bar(), "pressHeaderBarButtonItem", {
    nativeEvent: { buttonId: item?.["buttonId"] },
  });
}

function pressMenu(title: string) {
  const menu = items("Right").find((entry) => entry["type"] === "menu");
  const action = records(field(field(menu, "menu"), "items")).find(
    (entry) => entry["title"] === title,
  );
  fireEvent(bar(), "pressHeaderBarButtonMenuItem", {
    nativeEvent: { menuId: action?.["menuId"] },
  });
}

describe("Drawer (iPhone)", () => {
  it("puts the transcript under a transparent bar with the sidebar beneath", () => {
    renderDrawer();
    expect(screen.getByText("Transcript")).toBeTruthy();
    expect(
      screen.getByTestId("conversation-drawer", {
        includeHiddenElements: true,
      }),
    ).toHaveTextContent("Workspaces");
    expect(bar().props).toMatchObject({
      translucent: true,
      hideBackButton: true,
      title: "",
    });
  });

  it("opens the sidebar from the leading item", () => {
    const { onOpen } = renderDrawer();
    expect(items("Left")).toEqual([
      expect.objectContaining({
        title: "Open sidebar",
        icon: { type: "sfSymbol", name: "line.3.horizontal" },
      }),
    ]);
    press("Left", "Open sidebar");
    expect(onOpen).toHaveBeenCalledTimes(1);
  });

  it("creates chats and opens the tools from trailing items, disabled as asked", () => {
    const { onCreate, onTools, rerender } = renderDrawer();
    press("Right", "New chat");
    press("Right", "Git, Desktop, Terminal & Files");
    expect(onCreate).toHaveBeenCalledTimes(1);
    expect(onTools).toHaveBeenCalledTimes(1);
    rerender({ canCreate: false, canOpenTools: false });
    expect(items("Right")).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ title: "New chat", disabled: true }),
        expect.objectContaining({
          title: "Git, Desktop, Terminal & Files",
          disabled: true,
        }),
      ]),
    );
  });

  it("titles the overflow menu with the workspace and reports its actions", () => {
    const { onMenuAction } = renderDrawer();
    const menu = items("Right").find((entry) => entry["type"] === "menu");
    expect(menu).toMatchObject({
      title: "More",
      menu: { title: "backend", singleSelection: false },
    });
    expect(records(field(field(menu, "menu"), "items"))).toEqual([
      expect.objectContaining({
        title: "Rename",
        icon: { type: "sfSymbol", name: "pencil" },
      }),
      expect.objectContaining({
        title: "Delete",
        destructive: true,
        disabled: true,
      }),
    ]);
    pressMenu("Rename");
    expect(onMenuAction).toHaveBeenCalledWith("rename");
  });

  it("leaves out an empty overflow menu", () => {
    renderDrawer({ menuActions: [] });
    expect(items("Right").map((entry) => entry["type"])).toEqual([
      "button",
      "button",
    ]);
  });

  it("turns the bar into a subagent page: back, its title, only the menu", () => {
    const onBack = jest.fn();
    renderDrawer({ detail: { ...subagent, onBack } });
    expect(items("Left")).toEqual([
      expect.objectContaining({
        title: "Back",
        accessibilityLabel: "Back to Fix tests",
        icon: { type: "sfSymbol", name: "chevron.backward" },
      }),
    ]);
    press("Left", "Back");
    expect(onBack).toHaveBeenCalledTimes(1);
    expect(items("Right").map((entry) => entry["type"])).toEqual(["menu"]);
    const title = screen.getByTestId("chat-detail-title");
    expect(title).toHaveProp(
      "accessibilityLabel",
      "Map the API, Explorer · Working…",
    );
    // 750 points wide, 68 points on each side for a bar button.
    expect(title).toHaveStyle({ maxWidth: 614 });
  });

  it("updates its items with the props of the same render", () => {
    // Regression: the items were built from the previous render's props, so
    // e.g. New chat stayed disabled after the chat became ready.
    const onBack = jest.fn();
    const { rerender } = renderDrawer({ canCreate: false });
    rerender({
      canCreate: true,
      menuActions: [{ id: "archive", title: "Archive" }],
    });
    expect(items("Right")).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ title: "New chat", disabled: false }),
      ]),
    );
    const menu = items("Right").find((entry) => entry["type"] === "menu");
    expect(records(field(field(menu, "menu"), "items"))).toEqual([
      expect.objectContaining({ title: "Archive" }),
    ]);
    rerender({ detail: { ...subagent, onBack } });
    expect(items("Left")).toEqual([expect.objectContaining({ title: "Back" })]);
    expect(items("Right").map((entry) => entry["type"])).toEqual(["menu"]);
    press("Left", "Back");
    expect(onBack).toHaveBeenCalledTimes(1);
  });

  it("closes from the chat edge while open", () => {
    const { onClose } = renderDrawer({ visible: true });
    fireEvent.press(screen.getByRole("button", { name: "Close sidebar" }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
