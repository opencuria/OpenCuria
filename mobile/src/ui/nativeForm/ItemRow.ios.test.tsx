import { fireEvent, render, screen } from "@testing-library/react-native";
import { ProgressView } from "@expo/ui/swift-ui";
import { listRowBackground } from "@expo/ui/swift-ui/modifiers";
import type {
  NativeFormHeaderRow,
  NativeFormItemRow,
} from "../NativeForm.types";
import { statusColor } from "../statusColors";
import {
  field,
  first,
  modifierOf,
  nativeViews,
  spokenAs,
  viewsRenderedBy,
  viewsWithModifier,
} from "../testing.fixtures";
import { ThemeProvider, getTheme } from "../theme";
import { HeaderRow, ItemRow } from "./ItemRow.ios";

const light = getTheme("light");

type HostElement = ReturnType<typeof nativeViews>[number];

function ink(view: HostElement): unknown {
  return modifierOf(view, "foregroundStyle")?.["style"];
}

function item(row: Partial<NativeFormItemRow> = {}) {
  const handlers = { onPress: jest.fn(), onAction: jest.fn() };
  render(
    <ThemeProvider initialMode="light">
      <ItemRow
        surface={[listRowBackground(light.card)]}
        row={{
          kind: "item",
          id: "backend",
          title: "Backend",
          ...handlers,
          ...row,
        }}
      />
    </ThemeProvider>,
  );
  return handlers;
}

/** The one view that carries the row's card background. */
function surface(): HostElement {
  const views = viewsWithModifier("listRowBackground");
  expect(views).toHaveLength(1);
  return first(views);
}

function slots(view: HostElement, name: string): HostElement[] {
  return view.findAll(
    (node) =>
      typeof node.type === "string" && field(node.props, "name") === name,
  );
}

describe("ItemRow (iOS)", () => {
  it("is one borderless target spoken as its texts that runs the row", () => {
    const { onPress } = item({ subtitle: "Running" });
    const button = screen.getByTestId("backend");
    expect(modifierOf(button, "accessibilityLabel")).toMatchObject({
      label: "Backend, Running",
    });
    expect(modifierOf(button, "accessibilityAddTraits")).toMatchObject({
      traits: [],
    });
    expect(
      modifierOf(first(nativeViews({ text: "Backend" })), "font"),
    ).toMatchObject({
      weight: "regular",
    });
    expect(slots(surface(), "trigger")).toHaveLength(0);
    expect(nativeViews({ name: "actions" })).toHaveLength(0);
    fireEvent(button, "buttonPress");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("marks a selected row in bold with a checkmark inside its target", () => {
    item({ selected: true });
    const button = screen.getByTestId("backend");
    expect(modifierOf(button, "accessibilityAddTraits")).toMatchObject({
      traits: ["isSelected"],
    });
    expect(
      modifierOf(first(nativeViews({ text: "Backend" })), "font"),
    ).toMatchObject({
      weight: "semibold",
    });
    const check = first(nativeViews({ systemName: "checkmark" }));
    expect(modifierOf(check, "accessibilityHidden")).toMatchObject({
      hidden: true,
    });
    expect(button.findAll((node) => node === check)).toHaveLength(1);
  });

  it("leads the subtitle with the status dot in the subtitle's tone", () => {
    item({ subtitle: "Failed", subtitleTone: "danger", status: "critical" });
    expect(ink(first(nativeViews({ text: "Failed" })))).toMatchObject({
      color: light.danger,
    });
    expect(ink(first(viewsWithModifier("accessibilityHidden")))).toMatchObject({
      color: statusColor("critical", light),
    });
  });

  it("leads an agenda entry with aligned times in the leading tone", () => {
    item({ leadingText: "9:30", leadingCaption: "AM", leadingTone: "accent" });
    expect(
      modifierOf(screen.getByTestId("backend"), "accessibilityLabel"),
    ).toMatchObject({
      label: "9:30 AM, Backend",
    });
    const time = first(nativeViews({ text: "9:30" }));
    expect(modifierOf(time, "monospacedDigit")).toBeDefined();
    expect(ink(time)).toMatchObject({ color: light.primary });
    expect(ink(first(nativeViews({ text: "AM" })))).toMatchObject({
      color: light.primary,
    });
    expect(
      viewsWithModifier("frame").map(
        (view) => modifierOf(view, "frame")?.["minWidth"],
      ),
    ).toContain(84);
  });

  it("keeps a narrower time column without a caption", () => {
    item({ leadingText: "21:30" });
    const widths = viewsWithModifier("frame").map(
      (view) => modifierOf(view, "frame")?.["minWidth"],
    );
    expect(widths).toContain(62);
    expect(widths).not.toContain(84);
    expect(ink(first(nativeViews({ text: "21:30" })))).toMatchObject({
      color: light.text,
    });
  });

  it("puts a workspace's symbol on a 40 pt tile", () => {
    item({ symbol: "server.rack", tile: true });
    const tile = first(nativeViews({ systemName: "server.rack" }));
    expect(modifierOf(tile, "frame")).toMatchObject({ width: 40, height: 40 });
    expect(modifierOf(tile, "background")).toMatchObject({
      style: { color: light.controlFill },
      cornerRadius: 10,
    });
  });

  it("colors a plain leading symbol by its status", () => {
    item({ symbol: "xmark.circle", symbolStatus: "critical" });
    const symbol = first(nativeViews({ systemName: "xmark.circle" }));
    expect(modifierOf(symbol, "frame")).toMatchObject({ width: 28 });
    expect(ink(symbol)).toMatchObject({
      color: statusColor("critical", light),
    });
  });

  it("spins while busy and shows a badge", () => {
    item({ busy: true, badge: "Update" });
    expect(viewsRenderedBy(ProgressView)).toHaveLength(1);
    const badge = first(nativeViews({ text: "Update" }));
    expect(modifierOf(badge, "background")).toMatchObject({
      style: { color: light.controlFill },
      shape: "capsule",
    });
    expect(nativeViews({ text: "Update" })).toHaveLength(1);
  });

  it("puts an accessory beside the target in place of the badge", () => {
    const onOpen = jest.fn();
    item({
      badge: "Update",
      selected: true,
      disabled: true,
      accessory: { title: "Open", onPress: onOpen, testID: "open" },
    });
    expect(nativeViews({ text: "Update" })).toHaveLength(0);
    expect(viewsRenderedBy(ProgressView)).toHaveLength(0);
    const open = screen.getByTestId("open");
    expect(modifierOf(open, "disabled")).toMatchObject({ disabled: true });
    const check = first(nativeViews({ systemName: "checkmark" }));
    expect(
      screen.getByTestId("backend").findAll((node) => node === check),
    ).toHaveLength(0);
    expect(modifierOf(screen.getByTestId("backend"), "disabled")).toMatchObject(
      {
        disabled: true,
      },
    );
  });

  it("opens details from a trailing info button", () => {
    const onInfo = jest.fn();
    item({ onInfo });
    const info = first(spokenAs("Details for Backend"));
    fireEvent(info, "buttonPress");
    expect(onInfo).toHaveBeenCalledTimes(1);
  });

  it("speaks a custom info label", () => {
    item({ onInfo: jest.fn(), infoLabel: "About Backend" });
    expect(spokenAs("About Backend")).toHaveLength(1);
    expect(spokenAs("Details for Backend")).toHaveLength(0);
  });

  it("offers its actions in a context menu that carries the card background", () => {
    const { onAction } = item({
      actions: [
        { id: "rename", title: "Rename" },
        { id: "delete", title: "Delete", destructive: true },
      ],
    });
    expect(slots(surface(), "trigger")).toHaveLength(1);
    expect(first(nativeViews({ label: "Delete" }))).toHaveProp(
      "role",
      "destructive",
    );
    fireEvent(first(nativeViews({ label: "Rename" })), "buttonPress");
    expect(onAction).toHaveBeenCalledWith("rename");
  });

  it("swipes to leading and trailing actions; only leading ones run fully", () => {
    const { onAction } = item({
      leadingSwipe: [{ id: "pin", title: "Pin", symbol: "pin" }],
      trailingSwipe: [
        { id: "delete", title: "Delete", symbol: "trash", destructive: true },
      ],
    });
    expect(
      slots(surface(), "actions").map((slot) =>
        field(slot.props, "extraProps"),
      ),
    ).toEqual([
      { edge: "leading", allowsFullSwipe: true },
      { edge: "trailing", allowsFullSwipe: false },
    ]);
    fireEvent(first(nativeViews({ label: "Delete" })), "buttonPress");
    expect(onAction).toHaveBeenCalledWith("delete");
  });

  it("swipes to trailing actions alone", () => {
    item({
      trailingSwipe: [{ id: "mute", title: "Mute", symbol: "bell.slash" }],
    });
    expect(
      slots(surface(), "actions").map((slot) =>
        field(slot.props, "extraProps"),
      ),
    ).toEqual([{ edge: "trailing", allowsFullSwipe: false }]);
  });

  it("has no trailing swipe without trailing actions", () => {
    item({ leadingSwipe: [{ id: "pin", title: "Pin", symbol: "pin" }] });
    expect(
      nativeViews({ name: "actions" }).map((slot) =>
        field(slot.props, "extraProps"),
      ),
    ).toEqual([{ edge: "leading", allowsFullSwipe: true }]);
  });
});

describe("HeaderRow (iOS)", () => {
  function header(row: Partial<NativeFormHeaderRow> = {}) {
    const onAction = jest.fn();
    render(
      <ThemeProvider initialMode="light">
        <HeaderRow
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

  it("shows a 72 pt tile and a bold title on the canvas", () => {
    header();
    const tile = first(nativeViews({ systemName: "server.rack" }));
    expect(modifierOf(tile, "frame")).toMatchObject({ width: 72, height: 72 });
    expect(modifierOf(tile, "background")).toMatchObject({
      style: { color: light.card },
      cornerRadius: 18,
    });
    const title = first(nativeViews({ text: "Box" }));
    expect(modifierOf(title, "font")).toMatchObject({ weight: "bold" });
    expect(modifierOf(title, "lineLimit")).toMatchObject({ limit: 2 });
    expect(first(viewsWithModifier("listRowBackground"))).toBeTruthy();
    expect(
      modifierOf(
        first(viewsWithModifier("listRowBackground")),
        "listRowBackground",
      ),
    ).toMatchObject({
      color: "#00000000",
    });
    expect(viewsWithModifier("buttonStyle")).toHaveLength(0);
    // No (empty) glass container for the quick actions.
    expect(nativeViews({ spacing: 10 })).toHaveLength(0);
    expect(viewsWithModifier("multilineTextAlignment")).toHaveLength(1);
  });

  it("centers the status line under the title", () => {
    header({ subtitle: "Running", status: "positive", busy: true });
    const status = first(nativeViews({ text: "Running" }));
    expect(modifierOf(status, "multilineTextAlignment")).toMatchObject({
      alignment: "center",
    });
    expect(viewsWithModifier("controlSize")).toHaveLength(1);
  });

  it("runs glass quick actions, red when destructive and dimmed when disabled", () => {
    const onAction = header({
      actions: [
        { id: "start", title: "Start", symbol: "play" },
        { id: "delete", title: "Delete", symbol: "trash", destructive: true },
        {
          id: "share",
          title: "Share",
          symbol: "square.and.arrow.up",
          disabled: true,
        },
      ],
    });
    const start = screen.getByTestId("box-start");
    expect(modifierOf(start, "buttonStyle")).toMatchObject({ style: "glass" });
    expect(modifierOf(start, "tint")).toMatchObject({
      tint: { color: light.text },
    });
    fireEvent(start, "buttonPress");
    expect(onAction).toHaveBeenCalledWith("start");
    expect(screen.getByTestId("box-delete")).toHaveProp("role", "destructive");
    expect(ink(first(nativeViews({ systemName: "trash" })))).toMatchObject({
      color: light.danger,
    });
    expect(ink(first(nativeViews({ text: "Delete" })))).toMatchObject({
      color: light.text,
    });
    expect(
      modifierOf(screen.getByTestId("box-share"), "disabled"),
    ).toMatchObject({
      disabled: true,
    });
    expect(
      ink(first(nativeViews({ systemName: "square.and.arrow.up" }))),
    ).toMatchObject({
      color: light.subtleText,
    });
    expect(ink(first(nativeViews({ text: "Share" })))).toMatchObject({
      color: light.subtleText,
    });
    expect(screen.getByTestId("box-start")).not.toHaveProp("role");
  });
});
