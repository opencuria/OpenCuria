import { act, fireEvent, render } from "@testing-library/react-native";
import { NativeList } from "./NativeList";
import type { NativeListRow, NativeListSection } from "./NativeList.types";
import {
  describedAs,
  fireComposeModifierEvent,
  first,
  modifierOf,
  nativeViews,
  prop,
} from "./testing.fixtures";
import { ThemeProvider, getTheme } from "./theme";

// The app's tests replace the list; this one renders Expo UI's Compose views.
jest.unmock("./NativeList");

const light = getTheme("light");

function list(
  section: Partial<NativeListSection> = {},
  row: Partial<NativeListRow> = {},
) {
  const handlers = { onPress: jest.fn(), onAction: jest.fn() };
  render(
    <ThemeProvider initialMode="light">
      <NativeList
        sections={[
          {
            id: "chats",
            rows: [{ id: "chat-1", title: "Fix tests", ...handlers, ...row }],
            ...section,
          },
        ]}
      />
    </ThemeProvider>,
  );
  return handlers;
}

describe("NativeList (Android)", () => {
  it("lists clickable Material rows in ink colors", () => {
    const { onPress } = list();
    const row = first(describedAs("Fix tests"));
    expect(prop(row, "colors")).toMatchObject({
      containerColor: "#00000000",
      contentColor: light.text,
      supportingContentColor: light.mutedText,
    });
    expect(first(nativeViews({ text: "Fix tests" }))).toHaveProp(
      "fontWeight",
      "400",
    );
    expect(nativeViews({ slotName: "supportingContent" })).toHaveLength(0);
    expect(nativeViews({ strokeWidth: 2 })).toHaveLength(0);
    // A section without a title has no heading row.
    expect(nativeViews({ text: "" })).toHaveLength(0);
    fireComposeModifierEvent(row, "clickable");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("marks the selected row with a fill and a checkmark, unread in bold", () => {
    list({}, { selected: true, unread: true, subtitle: "2 min ago" });
    const row = first(describedAs("Fix tests, 2 min ago"));
    expect(prop(row, "colors")).toMatchObject({
      containerColor: light.controlFill,
    });
    expect(first(nativeViews({ text: "Fix tests" }))).toHaveProp(
      "fontWeight",
      "600",
    );
    expect(nativeViews({ text: "2 min ago" })).toHaveLength(1);
    expect(nativeViews({ size: 18, tint: light.text })).toHaveLength(1);
  });

  it("spins while the row works and is not clickable when disabled", () => {
    list({}, { busy: true, selected: true, disabled: true });
    const row = first(describedAs("Fix tests"));
    expect(modifierOf(row, "clickable")).toBeUndefined();
    expect(prop(row, "colors")).toMatchObject({
      contentColor: light.subtleText,
    });
    expect(nativeViews({ strokeWidth: 2 })).toHaveLength(1);
    expect(nativeViews({ size: 18, tint: light.text })).toHaveLength(0);
  });

  it("opens a row's overflow menu and closes it after an action", () => {
    const { onAction } = list(
      {},
      {
        actions: [
          { id: "rename", title: "Rename" },
          { id: "delete", title: "Delete", destructive: true },
        ],
      },
    );
    expect(nativeViews({ expanded: true })).toHaveLength(0);
    fireEvent(first(describedAs("Actions for Fix tests")), "buttonPressed");
    expect(nativeViews({ expanded: true })).toHaveLength(1);
    const items = nativeViews({ onItemPressed: expect.any(Function) });
    expect(items).toHaveLength(2);
    fireEvent(first(items), "itemPressed");
    expect(onAction).toHaveBeenCalledWith("rename");
    expect(nativeViews({ expanded: true })).toHaveLength(0);
  });

  it("closes a row's overflow menu when dismissed", () => {
    const { onAction } = list(
      {},
      { actions: [{ id: "rename", title: "Rename" }] },
    );
    fireEvent(first(describedAs("Actions for Fix tests")), "buttonPressed");
    act(() => {
      fireEvent(first(nativeViews({ expanded: true })), "dismissRequest");
    });
    expect(nativeViews({ expanded: true })).toHaveLength(0);
    expect(onAction).not.toHaveBeenCalled();
  });

  it("heads a workspace's rows with a button that opens it and a fold toggle", () => {
    const onOpen = jest.fn();
    const onExpandedChange = jest.fn();
    list({
      title: "Backend",
      onPress: onOpen,
      expanded: true,
      onExpandedChange,
      busy: true,
    });
    fireEvent(first(describedAs("Open workspace Backend")), "buttonPressed");
    expect(onOpen).toHaveBeenCalledTimes(1);
    expect(nativeViews({ strokeWidth: 2 })).toHaveLength(1);
    fireEvent(
      first(describedAs("Collapse workspace Backend")),
      "buttonPressed",
    );
    expect(onExpandedChange).toHaveBeenCalledWith(false);
    expect(describedAs("Fix tests")).toHaveLength(1);
  });

  it("hides a folded workspace's rows and offers to expand it", () => {
    const onExpandedChange = jest.fn();
    list({ title: "Backend", expanded: false, onExpandedChange });
    expect(describedAs("Fix tests")).toHaveLength(0);
    expect(describedAs("Open workspace Backend")).toHaveLength(0);
    expect(nativeViews({ text: "Backend" })).toHaveLength(1);
    fireEvent(first(describedAs("Expand workspace Backend")), "buttonPressed");
    expect(onExpandedChange).toHaveBeenCalledWith(true);
  });

  it("has no heading for a section without a title, nor a fold toggle without a handler", () => {
    list({ title: "Backend" });
    expect(describedAs("Expand workspace Backend")).toHaveLength(0);
    expect(describedAs("Collapse workspace Backend")).toHaveLength(0);
  });
});
