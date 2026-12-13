import { Platform } from "react-native";
import { fireEvent, screen } from "@testing-library/react-native";
import { renderDrawer, subagent } from "./Drawer.fixtures";
import {
  first,
  modifierOf,
  nativeViews,
  viewsWithModifier,
} from "./testing.fixtures";

// iPad keeps UIKit's adaptive split view. The app's tests replace the drawer.
jest.unmock("./Drawer");

let phone: PropertyDescriptor | undefined;
beforeEach(() => {
  phone = Object.getOwnPropertyDescriptor(Platform, "isPad");
  Object.defineProperty(Platform, "isPad", {
    configurable: true,
    get: () => true,
  });
});
afterEach(() => {
  if (phone) Object.defineProperty(Platform, "isPad", phone);
});

/** The split view (it carries the column visibility). */
function split() {
  return first(nativeViews({ columnVisibility: expect.any(String) }));
}

describe("Drawer (iPad)", () => {
  it("shows the detail column alone while closed and both while open", () => {
    const { rerender } = renderDrawer();
    expect(split().props).toMatchObject({
      columnVisibility: "detailOnly",
      preferredCompactColumn: "detail",
    });
    expect(screen.getByTestId("conversation-drawer")).toHaveTextContent(
      "Workspaces",
    );
    expect(screen.getByText("Transcript")).toBeTruthy();
    rerender({ visible: true });
    expect(split().props).toMatchObject({
      columnVisibility: "all",
      preferredCompactColumn: "sidebar",
    });
  });

  it("reports the columns UIKit shows as open or closed", () => {
    const { onOpen, onClose } = renderDrawer();
    fireEvent(split(), "columnVisibilityChange", {
      nativeEvent: { visibility: "detailOnly" },
    });
    expect(onClose).toHaveBeenCalledTimes(1);
    fireEvent(split(), "columnVisibilityChange", {
      nativeEvent: { visibility: "all" },
    });
    expect(onOpen).toHaveBeenCalledTimes(1);
    fireEvent(split(), "preferredCompactColumnChange", {
      nativeEvent: { column: "sidebar" },
    });
    expect(onOpen).toHaveBeenCalledTimes(2);
    fireEvent(split(), "preferredCompactColumnChange", {
      nativeEvent: { column: "detail" },
    });
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it("puts sidebar, New chat, tools and the overflow menu into the detail bar", () => {
    const { onOpen, onCreate, onTools, onMenuAction } = renderDrawer({
      canOpenTools: false,
    });
    fireEvent(screen.getByTestId("main-menu"), "buttonPress");
    expect(onOpen).toHaveBeenCalledTimes(1);
    const create = screen.getByTestId("new-chat");
    expect(modifierOf(create, "disabled")).toMatchObject({ disabled: false });
    fireEvent(create, "buttonPress");
    expect(onCreate).toHaveBeenCalledTimes(1);
    const tools = screen.getByTestId("workspace-tools");
    expect(modifierOf(tools, "disabled")).toMatchObject({ disabled: true });
    fireEvent(tools, "buttonPress");
    expect(onTools).toHaveBeenCalledTimes(1);
    expect(
      modifierOf(screen.getByTestId("main-menu"), "disabled"),
    ).toBeUndefined();
    expect(nativeViews({ label: "More" })).toHaveLength(1);
    fireEvent(first(nativeViews({ label: "Rename" })), "buttonPress");
    expect(onMenuAction).toHaveBeenCalledWith("rename");
    expect(screen.queryByTestId("chat-back")).toBeNull();
  });

  it("disables New chat until a chat can be created", () => {
    renderDrawer({ canCreate: false });
    expect(
      modifierOf(screen.getByTestId("new-chat"), "disabled"),
    ).toMatchObject({
      disabled: true,
    });
  });

  it("leaves out an empty overflow menu", () => {
    renderDrawer({ menuActions: [] });
    expect(nativeViews({ label: "More" })).toHaveLength(0);
  });

  it("shows a subagent with back, its title and only the overflow menu", () => {
    const onBack = jest.fn();
    renderDrawer({ detail: { ...subagent, onBack } });
    const back = screen.getByTestId("chat-back");
    expect(back).toHaveProp("label", "Back to Fix tests");
    fireEvent(back, "buttonPress");
    expect(onBack).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId("new-chat")).toBeNull();
    expect(screen.queryByTestId("workspace-tools")).toBeNull();
    expect(
      viewsWithModifier("navigationTitle").map((view) =>
        modifierOf(view, "navigationTitle"),
      ),
    ).toEqual([
      expect.objectContaining({ title: "" }),
      expect.objectContaining({ title: "Map the API" }),
    ]);
  });
});
