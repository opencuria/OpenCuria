import { act, fireEvent, render, screen } from "@testing-library/react-native";
import { NativeForm } from "./NativeForm";
import type {
  NativeFormEmptyState,
  NativeFormProps,
  NativeFormSection,
} from "./NativeForm.types";
import { toneColor } from "./nativeForm/shared";
import {
  describedAs,
  first,
  modifierOf,
  nativeViews,
  prop,
} from "./testing.fixtures";
import { ThemeProvider, getTheme } from "./theme";

type Fixtures = typeof import("./testing.fixtures");
type HostElement = ReturnType<typeof nativeViews>[number];

// The app's tests replace the form; this one renders Expo UI's Compose views.
jest.unmock("./NativeForm");
// Icons named by their symbol, so a test can tell which one is drawn.
jest.mock("./androidIcons", () =>
  jest.requireActual<Fixtures>("./testing.fixtures").namedAndroidIcons(),
);

const light = getTheme("light");

function form(props: Partial<NativeFormProps> = {}) {
  render(
    <ThemeProvider initialMode="light">
      <NativeForm sections={[]} {...props} />
    </ThemeProvider>,
  );
}

function notes(id: string, ...texts: string[]): NativeFormSection {
  return {
    id,
    rows: texts.map((text) => ({ kind: "note", id: text, text })),
  };
}

/** The nearest view around a text that carries a modifier of a type. */
function around(text: string, type: string): HostElement | null {
  let node = first(nativeViews({ text })).parent;
  while (node && modifierOf(node, type) === undefined) node = node.parent;
  return node;
}

/** A modifier of the nearest view around a text that has one. */
function modifierAround(text: string, type: string) {
  const node = around(text, type);
  if (!node) throw new Error(`No ${type} modifier around ${text}.`);
  return modifierOf(node, type);
}

/** The corners of the segment (rounded card) around a row's text. */
function corners(text: string): unknown {
  return modifierAround(text, "clip")?.["shape"];
}

/** The space above the segment around a row's text. */
function segmentTop(text: string): unknown {
  const segment = around(text, "clip");
  return segment && modifierOf(segment, "padding")?.["top"];
}

const SOME_NUMBER: unknown = expect.any(Number);

/** The lazy list, known by its content padding (only a bottom one). */
function list(): HostElement[] {
  return nativeViews({ contentPadding: { bottom: SOME_NUMBER } });
}

function spinners(): HostElement[] {
  return nativeViews({ trackColor: "#00000000" });
}

describe("NativeForm (Android)", () => {
  it("hosts a lazy list on the canvas in the theme's scheme and seed", () => {
    form({ sections: [notes("s", "One")], testID: "settings-form" });
    expect(screen.getByTestId("settings-form")).toHaveStyle({
      backgroundColor: light.background,
    });
    expect(first(nativeViews({ seedColor: light.seed }))).toHaveProp(
      "colorScheme",
      "light",
    );
    expect(prop(first(list()), "contentPadding")).toEqual({ bottom: 24 });
    expect(nativeViews({ isRefreshing: false })).toHaveLength(0);
  });

  it("keeps the bottom inset clear below the last section", () => {
    form({ sections: [notes("s", "One")], contentInsetBottom: 34 });
    expect(prop(first(list()), "contentPadding")).toEqual({ bottom: 58 });
  });

  it("rounds the outer corners of a section and spaces its rows 2 dp apart", () => {
    form({ sections: [notes("s", "One", "Two", "Three"), notes("t", "Only")] });
    const shape = (upper: number, lower: number) => ({
      type: "roundedCorner",
      topStart: upper,
      topEnd: upper,
      bottomStart: lower,
      bottomEnd: lower,
    });
    expect(corners("One")).toEqual(shape(20, 4));
    expect(corners("Two")).toEqual(shape(4, 4));
    expect(corners("Three")).toEqual(shape(4, 20));
    expect(corners("Only")).toEqual(shape(20, 20));
    expect(modifierAround("One", "background")).toMatchObject({
      color: light.card,
    });
    // 8 dp below the top bar, 24 dp between sections, 2 dp between rows.
    expect(["One", "Two", "Three", "Only"].map(segmentTop)).toEqual([
      8, 2, 2, 24,
    ]);
  });

  it("titles a section above its rows and adds the footer in its tone", () => {
    form({
      sections: [
        { ...notes("s", "One"), title: "General", footer: "Saved." },
        {
          ...notes("t", "Two"),
          title: "Danger zone",
          footer: "Cannot be undone.",
          footerTone: "danger",
        },
      ],
    });
    const text = (value: string) => first(nativeViews({ text: value }));
    expect(text("General")).toHaveProp("typography", "titleMedium");
    expect(modifierOf(text("General"), "padding")).toMatchObject({ top: 8 });
    expect(modifierOf(text("Danger zone"), "padding")).toMatchObject({
      top: 24,
    });
    // The title holds the space above the first row.
    expect([segmentTop("One"), segmentTop("Two")]).toEqual([0, 0]);
    expect(text("Saved.")).toHaveProp("color", toneColor(light));
    expect(text("Cannot be undone.")).toHaveProp(
      "color",
      toneColor(light, "danger"),
    );
  });

  it("sets header and profile rows on the canvas above the segments", () => {
    form({
      sections: [
        notes("first", "Zero"),
        {
          id: "account",
          rows: [
            {
              kind: "header",
              id: "workspace",
              title: "Box",
              symbol: "server.rack",
              actions: [],
              onAction: jest.fn(),
            },
            {
              kind: "profile",
              id: "me",
              initials: "AL",
              title: "Ada Lovelace",
            },
            { kind: "note", id: "note", text: "Signed in." },
          ],
        },
      ],
    });
    // The first canvas row takes the section's lead, later ones 8 dp.
    expect(modifierAround("Box", "padding")).toMatchObject({ top: 24 });
    expect(modifierAround("Ada Lovelace", "padding")).toMatchObject({ top: 8 });
    // The header's symbol tile and the profile's spoken name, outside segments.
    expect(
      first(nativeViews({ source: { uri: "icon:server.rack" } })),
    ).toHaveProp("size", 32);
    expect(describedAs("Ada Lovelace")).toHaveLength(1);
    expect([around("Box", "clip"), around("Ada Lovelace", "clip")]).toEqual([
      null,
      null,
    ]);
    // 16 dp between the canvas rows and the first segment.
    expect(segmentTop("Signed in.")).toBe(16);
    expect(corners("Signed in.")).toMatchObject({
      topStart: 20,
      bottomEnd: 20,
    });
  });

  it.each([
    ["without", undefined],
    ["instead of", { title: "No chats", symbol: "tray" } as const],
  ])(
    "shows a spinner %s the empty state while the first load runs",
    (_, state) => {
      form({ loading: true, empty: state });
      expect(first(spinners())).toHaveProp("color", light.text);
      expect(list()).toHaveLength(0);
      expect(nativeViews({ text: "No chats" })).toHaveLength(0);
    },
  );

  it("shows the empty list without a load or an empty state", () => {
    form();
    expect(list()).toHaveLength(1);
    expect(spinners()).toHaveLength(0);
  });
});

describe("NativeForm (Android) empty state", () => {
  function empty(state: Partial<NativeFormEmptyState> = {}) {
    form({
      empty: {
        title: "No workspaces",
        description: "Create one to start an agent.",
        symbol: "server.rack",
        ...state,
      },
    });
  }

  it("shows the icon, title, description and an ink action", () => {
    const onPress = jest.fn();
    empty({
      action: {
        title: "New workspace",
        onPress,
        symbol: "server.rack",
        testID: "new-workspace",
      },
    });
    expect(first(nativeViews({ size: 44 }))).toHaveProp("source", {
      uri: "icon:server.rack",
    });
    const title = first(nativeViews({ text: "No workspaces" }));
    expect(title).toHaveProp("typography", "titleLarge");
    expect(modifierOf(title, "padding")).toMatchObject({ top: 8 });
    expect(
      first(nativeViews({ text: "Create one to start an agent." })),
    ).toHaveProp("color", light.mutedText);
    const action = first(describedAs("New workspace"));
    expect(modifierOf(action, "testID")).toMatchObject({
      testID: "new-workspace",
    });
    expect(prop(action, "colors")).toMatchObject({
      containerColor: light.primary,
      contentColor: light.primaryForeground,
    });
    expect(prop(action, "contentPadding")).toMatchObject({ start: 20 });
    expect(nativeViews({ size: 18 })).toHaveLength(1);
    expect(list()).toHaveLength(0);
    fireEvent(action, "buttonPressed");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("leaves out what the state does not give", () => {
    empty({
      symbol: "tortoise",
      description: undefined,
      action: { title: "Retry", onPress: jest.fn() },
    });
    expect(nativeViews({ size: 44 })).toHaveLength(0);
    const title = first(nativeViews({ text: "No workspaces" }));
    expect(modifierOf(title, "padding")).toMatchObject({ top: 0 });
    expect(nativeViews({ typography: "bodyMedium" })).toHaveLength(0);
    expect(prop(first(describedAs("Retry")), "contentPadding")).toMatchObject({
      start: 24,
    });
    expect(nativeViews({ size: 18 })).toHaveLength(0);
  });

  it("spins in place of a busy action", () => {
    empty({ action: { title: "Retry", onPress: jest.fn(), busy: true } });
    const busy = first(describedAs("Retry"));
    expect(prop(busy, "colors")).toBeUndefined();
    expect(nativeViews({ text: "Retry" })).toHaveLength(0);
    expect(first(spinners())).toHaveProp("color", light.text);
  });

  it("offers no action when the state has none", () => {
    empty();
    expect(nativeViews({ text: "No workspaces" })).toHaveLength(1);
    expect(nativeViews({ typography: "labelLarge" })).toHaveLength(0);
  });
});

describe("NativeForm (Android) pull to refresh", () => {
  it("refreshes on a pull and shows the indicator until the reload settles", async () => {
    let settle = (): void => undefined;
    const onRefresh = jest.fn(
      () =>
        new Promise<void>((resolve) => {
          settle = resolve;
        }),
    );
    form({ sections: [notes("s", "One")], onRefresh });
    const box = () => first(nativeViews({ isRefreshing: expect.any(Boolean) }));
    expect(box()).toHaveProp("isRefreshing", false);
    expect(prop(box(), "indicator")).toEqual({
      color: light.text,
      containerColor: light.raised,
    });
    expect(list()).toHaveLength(1);
    fireEvent(box(), "refresh");
    expect(onRefresh).toHaveBeenCalledTimes(1);
    expect(box()).toHaveProp("isRefreshing", true);
    await act(async () => {
      settle();
      await Promise.resolve();
    });
    expect(box()).toHaveProp("isRefreshing", false);
  });
});
