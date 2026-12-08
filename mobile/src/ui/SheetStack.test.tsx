import { processColor } from "react-native";
import { act, fireEvent, screen } from "@testing-library/react-native";
import { Circle } from "lucide-react-native";
import { detailPage, renderSheetStack, rootPage } from "./SheetStack.fixtures";
import { field, first, nativeViews, prop, records } from "./testing.fixtures";

// The app's tests replace the stack; this one renders the native stack
// (and the real navigation colors of NativeScreen).
jest.unmock("./SheetStack");
jest.unmock("./NativeScreen");
jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

const root = rootPage;
const detail = detailPage;

const stack = renderSheetStack;

/** The native bar of the page titled `title`. */
function bar(title: string) {
  return first(nativeViews({ title }));
}

/** The bar's trailing items as the native header receives them. */
function rightItems(title: string): Record<string, unknown>[] {
  return records(prop(bar(title), "headerRightBarButtonItems"));
}

/** Presses the trailing button labeled `label`. */
function pressItem(title: string, label: string) {
  const item = rightItems(title).find((entry) => entry["title"] === label);
  fireEvent(bar(title), "pressHeaderBarButtonItem", {
    nativeEvent: { buttonId: item?.["buttonId"] },
  });
}

/** Every menu action under the bar's trailing items, depth first. */
function menuActions(
  entries: Record<string, unknown>[],
): Record<string, unknown>[] {
  return entries.flatMap((entry) =>
    "menuId" in entry
      ? [entry]
      : menuActions(records(entry["items"] ?? field(entry["menu"], "items"))),
  );
}

function pressMenuAction(title: string, label: string) {
  const action = menuActions(rightItems(title)).find(
    (entry) => entry["title"] === label,
  );
  fireEvent(bar(title), "pressHeaderBarButtonMenuItem", {
    nativeEvent: { menuId: action?.["menuId"] },
  });
}

describe("SheetStack", () => {
  it("shows the root page under a transparent bar and publishes the bar height", () => {
    const { onBarHeight } = stack();
    expect(bar("Chats").props).toMatchObject({
      translucent: true,
      hideBackButton: true,
    });
    expect(screen.getByTestId("chats")).toBeTruthy();
    const inset = Number(prop(screen.getByTestId("root-inset"), "children"));
    expect(inset).toBeGreaterThan(0);
    expect(onBarHeight).toHaveBeenLastCalledWith(inset);
    expect(rightItems("Chats")).toEqual([]);
  });

  it("puts page actions into the bar and calls the latest handler", () => {
    const onPress = jest.fn();
    const { rerender } = stack({
      root: {
        ...root,
        actions: [
          {
            id: "record",
            label: "Record",
            symbol: "record.circle",
            icon: Circle,
            tint: "#FF3B30",
            accessibilityHint: "Starts a recording",
            standalone: true,
            onPress,
          },
          {
            id: "add",
            label: "New chat",
            symbol: "plus",
            icon: Circle,
            disabled: true,
            onPress,
          },
        ],
      },
    });
    // UIKit lays trailing items out from the edge inwards.
    expect(rightItems("Chats")).toEqual([
      expect.objectContaining({ title: "New chat", disabled: true }),
      expect.objectContaining({
        title: "Record",
        icon: { type: "sfSymbol", name: "record.circle" },
        tintColor: processColor("#FF3B30"),
        accessibilityHint: "Starts a recording",
        accessibilityLabel: "Record",
        sharesBackground: false,
      }),
    ]);
    expect(rightItems("Chats")[0]).not.toHaveProperty("sharesBackground");
    const latest = jest.fn();
    const other = jest.fn();
    rerender({
      root: {
        ...root,
        actions: [
          {
            id: "record",
            label: "Record",
            symbol: "record.circle",
            icon: Circle,
            onPress: latest,
          },
          {
            id: "add",
            label: "New chat",
            symbol: "plus",
            icon: Circle,
            onPress: other,
          },
        ],
      },
    });
    pressItem("Chats", "New chat");
    expect(other).toHaveBeenCalledTimes(1);
    expect(latest).not.toHaveBeenCalled();
    pressItem("Chats", "Record");
    expect(latest).toHaveBeenCalledTimes(1);
    expect(onPress).not.toHaveBeenCalled();
  });

  it("offers an overflow menu of non-empty sections with toggle states", () => {
    const onSelect = jest.fn();
    stack({
      root: {
        ...root,
        menu: {
          label: "More",
          onSelect,
          sections: [
            { id: "empty", title: "Nothing", actions: [] },
            {
              id: "view",
              title: "Show",
              actions: [
                { id: "archived", title: "Archived", selected: true },
                {
                  id: "drafts",
                  title: "Drafts",
                  selected: false,
                  symbol: "doc",
                },
              ],
            },
            {
              id: "danger",
              actions: [
                {
                  id: "clear",
                  title: "Clear all",
                  subtitle: "Deletes every chat",
                  destructive: true,
                  disabled: true,
                },
              ],
            },
          ],
        },
      },
    });
    const [menu] = rightItems("Chats");
    expect(menu).toMatchObject({
      type: "menu",
      title: "More",
      icon: { type: "sfSymbol", name: "ellipsis" },
      changesSelectionAsPrimaryAction: false,
      menu: { singleSelection: false },
    });
    const sections = field(field(menu, "menu"), "items");
    expect(sections).toEqual([
      expect.objectContaining({
        title: "Show",
        displayInline: true,
        singleSelection: false,
      }),
      expect.objectContaining({ title: "", displayInline: true }),
    ]);
    const actions = menuActions(rightItems("Chats"));
    expect(actions).toEqual([
      expect.objectContaining({ title: "Archived", state: "on" }),
      expect.objectContaining({
        title: "Drafts",
        state: "off",
        icon: { type: "sfSymbol", name: "doc" },
      }),
      expect.objectContaining({
        title: "Clear all",
        subtitle: "Deletes every chat",
        destructive: true,
        disabled: true,
      }),
    ]);
    expect(actions[2]).not.toHaveProperty("state");
    pressMenuAction("Chats", "Drafts");
    expect(onSelect).toHaveBeenCalledWith("drafts");
  });

  it("has no menu when every section is empty", () => {
    stack({
      root: {
        ...root,
        menu: {
          label: "More",
          onSelect: jest.fn(),
          sections: [{ id: "a", actions: [] }],
        },
      },
    });
    expect(rightItems("Chats")).toEqual([]);
  });

  it("pushes the detail page with a back button and a two-line title clear of the items", () => {
    stack({
      detail: {
        ...detail,
        actions: [
          {
            id: "share",
            label: "Share",
            symbol: "square.and.arrow.up",
            icon: Circle,
            onPress: jest.fn(),
          },
        ],
      },
      detailShown: true,
    });
    expect(screen.getByTestId("chat")).toBeTruthy();
    const title = screen.getByTestId("chat-title");
    expect(title).toHaveProp("accessibilityLabel", "Fix tests, backend");
    // 750 points wide: 750 - 2 * (16 + max(44 back, 44 item) + 8) = 614.
    expect(title).toHaveStyle({ maxWidth: 614 });
    expect(bar("Fix tests")).toHaveProp("hideBackButton", false);
  });

  it("keeps a root title clear of its trailing items, grouped or standalone", () => {
    const action = (id: string, standalone: boolean) => ({
      id,
      label: id,
      symbol: "plus" as const,
      icon: Circle,
      standalone,
      onPress: jest.fn(),
    });
    stack({
      root: { ...root, subtitle: "backend", actions: [action("a", true)] },
    });
    // One standalone item, no back button: 750 - 2 * (16 + 44 + 8) = 614.
    expect(screen.getByTestId("chats-title")).toHaveStyle({ maxWidth: 614 });
    stack({
      root: {
        ...root,
        subtitle: "backend",
        actions: [action("a", true), action("b", true), action("c", false)],
        menu: {
          label: "More",
          onSelect: jest.fn(),
          sections: [{ id: "s", actions: [{ id: "x", title: "X" }] }],
        },
      },
    });
    // Four items in three groups: 4 * 44 + 2 * 8 = 192; 750 - 2 * 216 = 318.
    expect(screen.getByTestId("chats-title")).toHaveStyle({ maxWidth: 318 });
  });

  it("keeps a detail title clear of the back button when it has no items", () => {
    stack({ detail, detailShown: true });
    // 750 - 2 * (16 + 44 + 8) = 614.
    expect(screen.getByTestId("chat-title")).toHaveStyle({ maxWidth: 614 });
  });

  it("follows detailShown both ways and reports a native back", () => {
    const { rerender, onDetailShownChange } = stack({ detail });
    expect(screen.queryByTestId("chat")).toBeNull();
    rerender({ detail, detailShown: true });
    expect(screen.getByTestId("chat")).toBeTruthy();
    expect(onDetailShownChange).not.toHaveBeenCalled();
    const detailScreen = first(
      nativeViews({ screenId: expect.stringContaining("detail") }),
    );
    act(() => {
      fireEvent(detailScreen, "dismissed", {
        nativeEvent: { dismissCount: 1 },
      });
    });
    expect(onDetailShownChange).toHaveBeenCalledWith(false);
  });

  it("goes back when detailShown turns false, without reporting it", () => {
    const { rerender, onDetailShownChange } = stack({
      detail,
      detailShown: true,
    });
    expect(screen.getByTestId("chat")).toBeTruthy();
    rerender({ detail, detailShown: false });
    expect(screen.queryByTestId("chat")).toBeNull();
    expect(onDetailShownChange).not.toHaveBeenCalled();
  });

  it("ignores detailShown without a detail page", () => {
    // Navigating to a page that is not there makes react-navigation complain.
    const error = jest
      .spyOn(console, "error")
      .mockImplementation(() => undefined);
    stack({ detailShown: true });
    expect(error).not.toHaveBeenCalled();
    error.mockRestore();
    expect(screen.getByTestId("chats")).toBeTruthy();
    expect(nativeViews({ title: "Fix tests" })).toHaveLength(0);
  });
});
