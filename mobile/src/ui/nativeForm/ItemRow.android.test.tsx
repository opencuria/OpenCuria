import { act, fireEvent, render } from "@testing-library/react-native";
import type {
  NativeFormHeaderRow,
  NativeFormItemRow,
} from "../NativeForm.types";
import { statusColor } from "../statusColors";
import {
  describedAs,
  fireComposeModifierEvent,
  first,
  modifierOf,
  nativeViews,
  prop,
  viewsWithModifier,
} from "../testing.fixtures";
import { ThemeProvider, getTheme } from "../theme";
import { HeaderRow, ItemRow } from "./ItemRow.android";

type Fixtures = typeof import("../testing.fixtures");

// Icons named by their symbol, so a test can tell which one is drawn.
jest.mock("../androidIcons", () =>
  jest.requireActual<Fixtures>("../testing.fixtures").namedAndroidIcons(),
);

const light = getTheme("light");

type HostElement = ReturnType<typeof nativeViews>[number];

function item(row: Partial<NativeFormItemRow> = {}) {
  const handlers = { onPress: jest.fn(), onAction: jest.fn() };
  const view = (shown: Partial<NativeFormItemRow>) => (
    <ThemeProvider initialMode="light">
      <ItemRow
        row={{
          kind: "item",
          id: "backend",
          title: "Backend",
          ...handlers,
          ...shown,
        }}
      />
    </ThemeProvider>
  );
  const { rerender } = render(view(row));
  return {
    ...handlers,
    change: (next: Partial<NativeFormItemRow>) => {
      rerender(view(next));
    },
  };
}

/** The row's ListItem (it carries the row's test id). */
function listItem(): HostElement {
  return first(
    viewsWithModifier("testID").filter(
      (view) => prop(view, "colors") !== undefined,
    ),
  );
}

function title(): HostElement {
  return first(nativeViews({ text: "Backend" }));
}

function slot(name: string): HostElement[] {
  return nativeViews({ slotName: name });
}

function iconSources(): unknown[] {
  return nativeViews({ inheritTint: true }).map((icon) => prop(icon, "source"));
}

describe("ItemRow (Android)", () => {
  it("is a clickable Material row in ink, spoken as its texts", () => {
    const { onPress } = item({ subtitle: "Running" });
    const row = listItem();
    expect(prop(row, "colors")).toMatchObject({
      containerColor: "#00000000",
      contentColor: light.text,
    });
    expect(modifierOf(row, "testID")).toMatchObject({ testID: "backend" });
    expect(modifierOf(row, "semantics")).toMatchObject({
      contentDescription: "Backend, Running",
    });
    expect(title().props).toMatchObject({
      color: light.text,
      fontWeight: "400",
    });
    expect(slot("leadingContent")).toHaveLength(0);
    expect(slot("trailingContent")).toHaveLength(0);
    fireComposeModifierEvent(row, "combinedClickable", { event: "longClick" });
    expect(nativeViews({ expanded: true })).toHaveLength(0);
    fireComposeModifierEvent(row, "combinedClickable", { event: "click" });
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("is quiet and not clickable while disabled", () => {
    item({ disabled: true, testID: "row" });
    expect(modifierOf(listItem(), "testID")).toMatchObject({ testID: "row" });
    expect(modifierOf(listItem(), "combinedClickable")).toBeUndefined();
    expect(title()).toHaveProp("color", light.subtleText);
  });

  it("is not clickable without an action or menu", () => {
    item({ onPress: undefined });
    expect(modifierOf(listItem(), "combinedClickable")).toBeUndefined();
  });

  it("marks the selected row in bold with a checkmark", () => {
    item({ selected: true });
    expect(title()).toHaveProp("fontWeight", "600");
    expect(slot("trailingContent")).toHaveLength(1);
    expect(iconSources()).toEqual([{ uri: "icon:checkmark" }]);
  });

  it("leads the subtitle with the status dot in its tone", () => {
    item({ subtitle: "Failed", subtitleTone: "danger", status: "critical" });
    expect(slot("supportingContent")).toHaveLength(1);
    expect(first(nativeViews({ text: "Failed" }))).toHaveProp(
      "color",
      light.danger,
    );
    expect(
      viewsWithModifier("background").map(
        (view) => modifierOf(view, "background")?.["color"],
      ),
    ).toContain(statusColor("critical", light));
  });

  it("leads an agenda entry with its times in a column for the caption", () => {
    item({ leadingText: "9:30", leadingCaption: "AM", leadingTone: "warning" });
    expect(modifierOf(listItem(), "semantics")).toMatchObject({
      contentDescription: "9:30 AM, Backend",
    });
    const times = first(viewsWithModifier("defaultMinSize"));
    expect(modifierOf(times, "defaultMinSize")).toMatchObject({ minWidth: 92 });
    expect(first(nativeViews({ text: "9:30" })).props).toMatchObject({
      color: light.warning,
      typography: "titleLarge",
    });
    expect(first(nativeViews({ text: "AM" }))).toHaveProp(
      "color",
      light.warning,
    );
  });

  it("keeps a narrower time column without a caption, in ink", () => {
    item({ leadingText: "21:30" });
    expect(
      modifierOf(first(viewsWithModifier("defaultMinSize")), "defaultMinSize"),
    ).toMatchObject({
      minWidth: 72,
    });
    expect(first(nativeViews({ text: "21:30" }))).toHaveProp(
      "color",
      light.text,
    );
  });

  it("puts a symbol on a 40 dp tile or an app's image in it", () => {
    item({ symbol: "play.fill", tile: true });
    const tile = first(nativeViews({ contentAlignment: "center" }));
    expect(modifierOf(tile, "size")).toMatchObject({ width: 40, height: 40 });
    expect(modifierOf(tile, "clip")).toMatchObject({
      shape: { type: "roundedCorner", radius: 12 },
    });
    expect(iconSources()).toEqual([{ uri: "icon:play.fill" }]);
  });

  it("fills the tile with an image", () => {
    item({ image: "file:///app.png" });
    expect(slot("leadingContent")).toHaveLength(1);
    expect(
      prop(first(nativeViews({ contentScale: "crop" })), "source"),
    ).toMatchObject({
      uri: "file:///app.png",
    });
  });

  it("leads with a plain symbol's own icon in ink", () => {
    item({ symbol: "play.fill" });
    const icon = first(nativeViews({ size: 24 }));
    expect(icon).toHaveProp("tint", light.text);
    expect(prop(icon, "source")).toEqual({ uri: "icon:play.fill" });
  });

  it("colors a plain symbol by its status, the workspace icon standing in", () => {
    item({ symbol: "hare", symbolStatus: "critical" });
    const icon = first(nativeViews({ size: 24 }));
    expect(icon).toHaveProp("tint", statusColor("critical", light));
    expect(prop(icon, "source")).toEqual({ uri: "icon:server.rack" });
  });

  it("spins while busy and shows a badge without an accessory", () => {
    item({ busy: true, badge: "Update" });
    expect(nativeViews({ trackColor: "#00000000" })).toHaveLength(1);
    const badge = first(nativeViews({ text: "Update" }));
    expect(modifierOf(badge, "background")).toMatchObject({
      color: light.controlFill,
    });
  });

  it("builds a new list item when its trailing slot comes or goes", () => {
    // Compose keeps drawing the slots a list item was built with.
    const { change } = item();
    const plain = listItem();
    change({ busy: true });
    const busy = listItem();
    expect(busy).not.toBe(plain);
    expect(slot("trailingContent")).toHaveLength(1);
    change({ badge: "Update" });
    expect(listItem()).toBe(busy);
    change({});
    expect(listItem()).not.toBe(busy);
    expect(slot("trailingContent")).toHaveLength(0);
  });

  it("puts an accessory in place of the badge, disabled with the row", () => {
    const onOpen = jest.fn();
    item({
      badge: "Update",
      disabled: true,
      accessory: { title: "Open", onPress: onOpen },
    });
    expect(nativeViews({ text: "Update" })).toHaveLength(0);
    expect(first(describedAs("Open"))).toHaveProp("enabled", false);
  });

  it("opens details from a trailing info button", () => {
    const onInfo = jest.fn();
    item({ onInfo, infoLabel: "About Backend" });
    expect(describedAs("Details for Backend")).toHaveLength(0);
    fireEvent(first(describedAs("About Backend")), "buttonPressed");
    expect(onInfo).toHaveBeenCalledTimes(1);
  });

  it("names its info button after the row by default", () => {
    item({ onInfo: jest.fn() });
    expect(describedAs("Details for Backend")).toHaveLength(1);
  });

  it("joins swipe actions into the row's menu and drops the info button", () => {
    const { onAction } = item({
      onInfo: jest.fn(),
      leadingSwipe: [
        { id: "pin", title: "Pin", symbol: "pin" },
        { id: "rename", title: "Rename swipe", symbol: "pencil" },
      ],
      actions: [
        { id: "rename", title: "Rename", symbol: "square.and.pencil" },
        { id: "archive", title: "Archive", disabled: true },
      ],
      trailingSwipe: [
        { id: "delete", title: "Delete", symbol: "trash", destructive: true },
      ],
    });
    expect(describedAs("Details for Backend")).toHaveLength(0);
    const entries = nativeViews({ onItemPressed: expect.any(Function) });
    expect(
      nativeViews({ typography: "labelLarge" }).map((text) =>
        prop(text, "text"),
      ),
    ).toEqual(["Pin", "Rename", "Archive", "Delete"]);
    expect(entries.map((entry) => prop(entry, "enabled"))).toEqual([
      true,
      true,
      false,
      true,
    ]);
    expect(prop(entries[3] ?? first(entries), "elementColors")).toMatchObject({
      textColor: light.danger,
    });
    // Not every entry has a bundled icon, so none shows one.
    expect(slot("leadingIcon")).toHaveLength(0);
    fireEvent(first(describedAs("Actions for Backend")), "buttonPressed");
    expect(nativeViews({ expanded: true })).toHaveLength(1);
    fireEvent(first(entries), "itemPressed");
    expect(onAction).toHaveBeenCalledWith("pin");
    expect(nativeViews({ expanded: true })).toHaveLength(0);
  });

  it("shows menu icons when every entry has one, and opens the menu on a long press", () => {
    item({
      actions: [
        { id: "copy", title: "Copy", symbol: "doc.on.doc" },
        { id: "share", title: "Share", symbol: "square.and.arrow.up" },
      ],
    });
    expect(slot("leadingIcon")).toHaveLength(2);
    fireComposeModifierEvent(listItem(), "combinedClickable", {
      event: "longClick",
    });
    expect(nativeViews({ expanded: true })).toHaveLength(1);
    act(() => {
      fireEvent(first(nativeViews({ expanded: true })), "dismissRequest");
    });
    expect(nativeViews({ expanded: true })).toHaveLength(0);
  });

  it("opens a disabled row's menu only from its button", () => {
    item({
      disabled: true,
      onPress: undefined,
      actions: [{ id: "copy", title: "Copy" }],
    });
    expect(modifierOf(listItem(), "combinedClickable")).toBeUndefined();
    expect(describedAs("Actions for Backend")).toHaveLength(1);
  });
});

describe("HeaderRow (Android)", () => {
  function header(row: Partial<NativeFormHeaderRow> = {}) {
    const onAction = jest.fn();
    render(
      <ThemeProvider initialMode="light">
        <HeaderRow
          top={20}
          row={{
            kind: "header",
            id: "box",
            title: "Box",
            symbol: "server.rack",
            actions: [],
            onAction,
            ...row,
          }}
        />
      </ThemeProvider>,
    );
    return onAction;
  }

  it("centers a 72 dp tile and the title below the given top", () => {
    header();
    expect(
      modifierOf(first(viewsWithModifier("padding")), "padding"),
    ).toMatchObject({
      top: 20,
    });
    const tile = first(nativeViews({ contentAlignment: "center" }));
    expect(modifierOf(tile, "size")).toMatchObject({ width: 72, height: 72 });
    expect(modifierOf(tile, "background")).toMatchObject({ color: light.card });
    expect(first(nativeViews({ size: 32 }))).toHaveProp("tint", light.text);
    expect(first(nativeViews({ text: "Box" }))).toHaveProp("maxLines", 2);
    expect(
      nativeViews({ horizontalArrangement: expect.anything() }),
    ).toHaveLength(0);
  });

  it("centers the status line under the title", () => {
    header({ subtitle: "Running", status: "positive" });
    expect(first(nativeViews({ text: "Running" })).props).toMatchObject({
      maxLines: 2,
      textAlign: "center",
    });
  });

  it("runs tonal quick actions, red when destructive and dimmed when disabled", () => {
    const onAction = header({
      actions: [
        { id: "start", title: "Start", symbol: "play.fill" },
        { id: "delete", title: "Delete", symbol: "trash", destructive: true },
        {
          id: "share",
          title: "Share",
          symbol: "square.and.arrow.up",
          disabled: true,
        },
      ],
    });
    const start = first(describedAs("Start"));
    expect(modifierOf(start, "testID")).toMatchObject({ testID: "box-start" });
    expect(modifierOf(start, "size")).toMatchObject({ width: 52, height: 52 });
    expect(start).toHaveProp("enabled", true);
    fireEvent(start, "buttonPressed");
    expect(onAction).toHaveBeenCalledWith("start");
    const tints = nativeViews({ size: 22 }).map((icon) => prop(icon, "tint"));
    expect(tints).toEqual([light.text, light.danger, light.subtleText]);
    expect(first(describedAs("Share"))).toHaveProp("enabled", false);
    expect(first(nativeViews({ text: "Share" }))).toHaveProp(
      "color",
      light.subtleText,
    );
    expect(first(nativeViews({ text: "Delete" }))).toHaveProp(
      "color",
      light.text,
    );
    expect(
      first(nativeViews({ horizontalArrangement: { spacedBy: 8 } })),
    ).toBeTruthy();
  });

  it("packs five quick actions without gaps", () => {
    header({
      actions: ["a", "b", "c", "d", "e"].map((id) => ({
        id,
        title: id,
        symbol: "play.fill",
      })),
    });
    expect(
      nativeViews({ horizontalArrangement: { spacedBy: 0 } }),
    ).toHaveLength(1);
  });
});
