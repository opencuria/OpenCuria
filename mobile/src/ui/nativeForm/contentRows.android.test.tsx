import { act, fireEvent, render } from "@testing-library/react-native";
import { FormNavigationContext } from "../formNavigation";
import type {
  NativeFormCardRow,
  NativeFormLinkRow,
  NativeFormProfileRow,
} from "../NativeForm.types";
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
import { CardRow, LinkRow, ProfileRow } from "./contentRows.android";
import { sampleRow } from "./rowKinds.fixtures";

type Fixtures = typeof import("../testing.fixtures");

// Icons named by their symbol, so a test can tell which one is drawn.
jest.mock("../androidIcons", () =>
  jest.requireActual<Fixtures>("../testing.fixtures").namedAndroidIcons(),
);

const light = getTheme("light");

type HostElement = ReturnType<typeof nativeViews>[number];

function text(value: string): HostElement {
  return first(nativeViews({ text: value }));
}

function iconSources(): unknown[] {
  return nativeViews({ inheritTint: true }).map((icon) => prop(icon, "source"));
}

describe("LinkRow (Android)", () => {
  function link(row: Partial<NativeFormLinkRow> = {}, navigator = true) {
    const push = jest.fn();
    const element = <LinkRow row={{ ...sampleRow("link"), ...row }} />;
    render(
      <ThemeProvider initialMode="light">
        {navigator ? (
          <FormNavigationContext.Provider value={{ push }}>
            {element}
          </FormNavigationContext.Provider>
        ) : (
          element
        )}
      </ThemeProvider>,
    );
    const label = [row.title ?? "Models", row.subtitle, row.value]
      .filter(Boolean)
      .join(", ");
    return { push, row: first(describedAs(label)) };
  }

  it("pushes its page from the whole row, chevron trailing", () => {
    const { push, row } = link();
    expect(modifierOf(row, "testID")).toMatchObject({ testID: "link" });
    expect(text("Models").props).toMatchObject({
      color: light.text,
      maxLines: 1,
    });
    expect(iconSources()).toEqual([{ uri: "icon:chevron.right" }]);
    expect(first(nativeViews({ size: 24 }))).toHaveProp(
      "tint",
      light.subtleText,
    );
    expect(nativeViews({ trackColor: "#00000000" })).toHaveLength(0);
    fireComposeModifierEvent(row, "clickable");
    expect(push).toHaveBeenCalledWith("models");
  });

  it("leads with its icon and shows its subtitle and value in their tones", () => {
    link({
      symbol: "server.rack",
      subtitle: "Signed out",
      subtitleTone: "danger",
      value: "3",
      valueTone: "default",
      busy: true,
    });
    expect(iconSources()).toEqual([
      { uri: "icon:server.rack" },
      { uri: "icon:chevron.right" },
    ]);
    expect(text("Signed out")).toHaveProp("color", light.danger);
    expect(text("3")).toHaveProp("color", light.text);
    expect(nativeViews({ trackColor: "#00000000" })).toHaveLength(1);
  });

  it("mutes subtitle and value without a tone", () => {
    link({ subtitle: "ada@example.com", value: "Admin" });
    expect(text("ada@example.com")).toHaveProp("color", light.mutedText);
    expect(text("Admin")).toHaveProp("color", light.mutedText);
  });

  it("goes nowhere while disabled or outside a settings navigator", () => {
    const disabled = link({ disabled: true, testID: "account" });
    expect(modifierOf(disabled.row, "clickable")).toBeUndefined();
    expect(text("Models")).toHaveProp("color", light.subtleText);
    const standalone = link({}, false);
    expect(modifierOf(standalone.row, "clickable")).toBeUndefined();
  });
});

describe("ProfileRow (Android)", () => {
  function profile(row: Partial<NativeFormProfileRow> = {}) {
    render(
      <ThemeProvider initialMode="light">
        <ProfileRow top={24} row={{ ...sampleRow("profile"), ...row }} />
      </ThemeProvider>,
    );
  }

  it("centers the initials on a circle above the name, spoken together", () => {
    profile({ subtitle: "ada@example.com" });
    const hero = first(describedAs("Ada Lovelace, ada@example.com"));
    expect(modifierOf(hero, "padding")).toMatchObject({ top: 24 });
    const circle = first(nativeViews({ contentAlignment: "center" }));
    expect(modifierOf(circle, "size")).toMatchObject({ width: 88, height: 88 });
    expect(modifierOf(circle, "clip")).toMatchObject({
      shape: { type: "circle" },
    });
    expect(modifierOf(circle, "background")).toMatchObject({
      color: light.card,
    });
    expect(text("AL")).toHaveProp("typography", "headlineLarge");
    expect(text("Ada Lovelace")).toHaveProp("maxLines", 1);
    expect(text("ada@example.com")).toHaveProp("color", light.mutedText);
  });

  it("speaks only the name without a subtitle", () => {
    profile();
    expect(describedAs("Ada Lovelace")).toHaveLength(1);
    expect(nativeViews({ typography: "bodyMedium" })).toHaveLength(0);
  });
});

describe("CardRow (Android)", () => {
  function card(row: Partial<NativeFormCardRow> = {}) {
    const sample = { ...sampleRow("card"), ...row };
    render(
      <ThemeProvider initialMode="light">
        <CardRow row={sample} />
      </ThemeProvider>,
    );
    return {
      sample,
      // The pill is the one view with a test id.
      button: () => first(viewsWithModifier("testID")),
    };
  }

  it("runs its ink pill action", () => {
    const { sample, button } = card({ subtitle: "Organization" });
    expect(button().props).toMatchObject({
      enabled: true,
      colors: {
        containerColor: light.primary,
        contentColor: light.primaryForeground,
        disabledContainerColor: light.controlFill,
      },
    });
    expect(modifierOf(button(), "testID")).toMatchObject({ testID: "card" });
    expect(prop(button(), "shape")).toMatchObject({ type: "pill" });
    expect(text("Acme")).toHaveProp("typography", "titleMedium");
    expect(text("Organization")).toHaveProp("color", light.mutedText);
    expect(nativeViews({ expanded: false })).toHaveLength(0);
    fireEvent(button(), "buttonPressed");
    expect(sample.onAction).toHaveBeenCalledTimes(1);
  });

  it("disables its pill with the row", () => {
    const { button } = card({ disabled: true, testID: "org" });
    expect(button()).toHaveProp("enabled", false);
    expect(modifierOf(button(), "testID")).toMatchObject({ testID: "org" });
  });

  it("opens a menu of choices, the current one bold with a checkmark", () => {
    const onSelect = jest.fn();
    const { button } = card({
      onAction: undefined,
      actions: [
        { id: "acme", title: "Acme Inc", selected: true },
        { id: "beta", title: "Beta" },
      ],
      onSelect,
    });
    expect(nativeViews({ expanded: false })).toHaveLength(1);
    fireEvent(button(), "buttonPressed");
    expect(nativeViews({ expanded: true })).toHaveLength(1);
    expect(text("Acme Inc")).toHaveProp("fontWeight", "600");
    expect(text("Beta")).toHaveProp("fontWeight", "400");
    expect(nativeViews({ slotName: "trailingIcon" })).toHaveLength(1);
    expect(iconSources()).toEqual([{ uri: "icon:checkmark" }]);
    const entries = nativeViews({ onItemPressed: expect.any(Function) });
    fireEvent(entries[1] ?? first(entries), "itemPressed");
    expect(onSelect).toHaveBeenCalledWith("beta");
    expect(nativeViews({ expanded: true })).toHaveLength(0);
  });

  it("closes the menu when dismissed", () => {
    const { button } = card({
      onAction: undefined,
      actions: [{ id: "acme", title: "Acme Inc" }],
    });
    fireEvent(button(), "buttonPressed");
    act(() => {
      fireEvent(first(nativeViews({ expanded: true })), "dismissRequest");
    });
    expect(nativeViews({ expanded: true })).toHaveLength(0);
  });

  it("is a pill that does nothing with neither action nor choices", () => {
    const { button } = card({ onAction: undefined });
    expect(viewsWithModifier("testID")).toHaveLength(1);
    expect(() => {
      fireEvent(button(), "buttonPressed");
    }).not.toThrow();
    expect(nativeViews({ expanded: true })).toHaveLength(0);
    expect(nativeViews({ expanded: false })).toHaveLength(0);
  });
});
