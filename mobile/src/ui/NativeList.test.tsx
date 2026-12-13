import { fireEvent, render } from "@testing-library/react-native";
import { NativeList } from "./NativeList";
import type { NativeListProps, NativeListRow } from "./NativeList.types";
import {
  first,
  modifierOf,
  nativeViews,
  prop,
  spokenAs,
  viewsWithModifier,
} from "./testing.fixtures";
import { ThemeProvider, getTheme } from "./theme";

// The app's tests replace the list; this one renders Expo UI's SwiftUI views.
jest.unmock("./NativeList");

const dark = getTheme("dark");

function list(
  props: Partial<NativeListProps> = {},
  row: Partial<NativeListRow> = {},
  pressable = true,
) {
  const handlers = { onPress: jest.fn(), onAction: jest.fn() };
  const { onPress, onAction } = handlers;
  const rowHandlers = pressable ? { onPress, onAction } : { onAction };
  render(
    <ThemeProvider initialMode="dark">
      <NativeList
        sections={[
          {
            id: "chats",
            title: "Chats",
            rows: [
              { id: "chat-1", title: "Fix tests", ...rowHandlers, ...row },
            ],
          },
        ]}
        {...props}
      />
    </ThemeProvider>,
  );
  return handlers;
}

function rowButton(id = "chat-1") {
  return first(nativeViews({ testID: id }));
}

describe("NativeList (iOS)", () => {
  it("lists rows in inset grouped sections that open on press", () => {
    const { onPress } = list();
    expect(
      modifierOf(first(viewsWithModifier("listStyle")), "listStyle"),
    ).toMatchObject({
      style: "insetGrouped",
    });
    expect(nativeViews({ title: "Chats" })).toHaveLength(1);
    const button = rowButton();
    expect(modifierOf(button, "disabled")).toMatchObject({ disabled: false });
    expect(modifierOf(button, "accessibilityLabel")).toMatchObject({
      label: "Fix tests",
    });
    expect(
      modifierOf(first(nativeViews({ text: "Fix tests" })), "font"),
    ).toMatchObject({
      weight: "regular",
    });
    expect(nativeViews({ systemName: "checkmark" })).toHaveLength(0);
    expect(nativeViews({ systemName: "ellipsis" })).toHaveLength(0);
    fireEvent(button, "buttonPress");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("shows the subtitle, symbol, unread weight and the selection on a muted row", () => {
    list(
      {},
      {
        subtitle: "2 min ago",
        symbol: "bubble.left",
        unread: true,
        selected: true,
      },
    );
    expect(modifierOf(rowButton(), "accessibilityLabel")).toMatchObject({
      label: "Fix tests, 2 min ago",
    });
    expect(nativeViews({ text: "2 min ago" })).toHaveLength(1);
    expect(nativeViews({ systemName: "bubble.left" })).toHaveLength(1);
    expect(
      modifierOf(first(nativeViews({ text: "Fix tests" })), "font"),
    ).toMatchObject({
      weight: "semibold",
    });
    expect(nativeViews({ systemName: "checkmark" })).toHaveLength(1);
    expect(
      modifierOf(
        first(viewsWithModifier("listRowBackground")),
        "listRowBackground",
      ),
    ).toMatchObject({ color: dark.surfaceMuted });
  });

  it("spins instead of the selection mark while the row works", () => {
    list({}, { busy: true, selected: true });
    expect(nativeViews({ systemName: "checkmark" })).toHaveLength(0);
  });

  it("disables rows without a press handler or marked disabled", () => {
    list({}, {}, false);
    expect(modifierOf(rowButton(), "disabled")).toMatchObject({
      disabled: true,
    });
    list({}, { disabled: true });
    expect(modifierOf(rowButton(), "disabled")).toMatchObject({
      disabled: true,
    });
  });

  it("offers row actions in an overflow menu and a context menu", () => {
    const { onAction } = list(
      {},
      {
        actions: [
          { id: "rename", title: "Rename" },
          { id: "delete", title: "Delete", destructive: true, disabled: true },
        ],
      },
    );
    expect(nativeViews({ systemName: "ellipsis" })).toHaveLength(1);
    expect(spokenAs("Actions for Fix tests")).toHaveLength(1);
    const renames = nativeViews({ label: "Rename" });
    expect(renames).toHaveLength(2);
    const deletes = nativeViews({ label: "Delete" });
    expect(deletes.map((view) => prop(view, "role"))).toEqual([
      "destructive",
      "destructive",
    ]);
    expect(modifierOf(first(deletes), "disabled")).toMatchObject({
      disabled: true,
    });
    fireEvent(first(renames), "buttonPress");
    expect(onAction).toHaveBeenCalledWith("rename");
  });

  it("opens a workspace from its section header and folds its rows", () => {
    const onOpen = jest.fn();
    const onExpandedChange = jest.fn();
    render(
      <ThemeProvider initialMode="dark">
        <NativeList
          sidebar
          sections={[
            {
              id: "w1",
              title: "Backend",
              onPress: onOpen,
              selected: true,
              busy: true,
              expanded: true,
              onExpandedChange,
              rows: [],
            },
          ]}
        />
      </ThemeProvider>,
    );
    expect(
      modifierOf(first(viewsWithModifier("listStyle")), "listStyle"),
    ).toMatchObject({
      style: "sidebar",
    });
    expect(nativeViews({ title: "Backend" })).toHaveLength(0);
    const header = first(spokenAs("Open workspace Backend"));
    fireEvent(header, "buttonPress");
    expect(onOpen).toHaveBeenCalledTimes(1);
    expect(
      modifierOf(first(nativeViews({ text: "Backend" })), "foregroundStyle"),
    ).toMatchObject({
      style: { color: dark.primary },
    });
    const section = first(nativeViews({ isExpanded: true }));
    fireEvent(section, "isExpandedChange", {
      nativeEvent: { isExpanded: false },
    });
    expect(onExpandedChange).toHaveBeenCalledWith(false);
  });

  it("draws plain lists edge to edge on the surrounding surface", () => {
    list({ plain: true });
    const plain = first(viewsWithModifier("listStyle"));
    expect(modifierOf(plain, "listStyle")).toMatchObject({ style: "plain" });
    expect(modifierOf(plain, "scrollContentBackground")).toMatchObject({
      visible: "hidden",
    });
  });
});
