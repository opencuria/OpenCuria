import { fireEvent, render, screen } from "@testing-library/react-native";
import { Form, ProgressView } from "@expo/ui/swift-ui";
import type {
  NativeFormEmptyState,
  NativeFormProps,
  NativeFormSection,
} from "../NativeForm.types";
import {
  actAsync,
  first,
  fireModifierEvent,
  modifierOf,
  nativeViews,
  prop,
  spokenAs,
  viewsRenderedBy,
  viewsWithModifier,
} from "../testing.fixtures";
import { ThemeProvider, getTheme } from "../theme";
import { NativeFormContent } from "./FormContent.ios";
import { sampleRow } from "./rowKinds.fixtures";

const dark = getTheme("dark");

type HostElement = ReturnType<typeof nativeViews>[number];
type ContentProps = Parameters<typeof NativeFormContent>[0];

function content(props: Partial<ContentProps> = {}) {
  render(
    <ThemeProvider initialMode="dark">
      <NativeFormContent sections={[]} testID="form" {...props} />
    </ThemeProvider>,
  );
  return screen.getByTestId("form");
}

function ink(view: HostElement): unknown {
  return modifierOf(view, "foregroundStyle")?.["style"];
}

const SECTIONS: NativeFormSection[] = [
  { id: "general", title: "General", rows: [sampleRow("value")] },
  {
    id: "danger",
    footer: "Deleting cannot be undone.",
    footerTone: "danger",
    rows: [sampleRow("button")],
  },
];

const EMPTY: NativeFormEmptyState = {
  title: "No workspaces",
  description: "Create one to start.",
  symbol: "server.rack",
};

describe("NativeFormContent (iOS)", () => {
  it("lays its sections out as a SwiftUI form on the theme's canvas", () => {
    const form = content({ sections: SECTIONS });
    expect(viewsRenderedBy(Form)).toContain(form);
    expect(modifierOf(form, "scrollContentBackground")).toMatchObject({
      visible: "hidden",
    });
    expect(modifierOf(form, "background")).toMatchObject({
      style: { color: dark.background },
    });
    expect(modifierOf(form, "scrollDismissesKeyboard")).toMatchObject({
      mode: "interactively",
    });
    expect(modifierOf(form, "refreshable")).toBeUndefined();
    expect(nativeViews({ text: "Frankfurt" })).toHaveLength(1);
    expect(screen.getByTestId("button")).toBeTruthy();
  });

  it("heads titled sections prominently and colors footers by tone", () => {
    content({ sections: SECTIONS });
    const [general, danger] = nativeViews({
      headerProminence: undefined,
    }).filter((view) => modifierOf(view, "headerProminence") !== undefined);
    expect(general && prop(general, "title")).toBe("General");
    expect(general && modifierOf(general, "headerProminence")).toMatchObject({
      prominence: "increased",
    });
    expect(danger && prop(danger, "title")).toBeUndefined();
    expect(
      ink(first(nativeViews({ text: "Deleting cannot be undone." }))),
    ).toMatchObject({
      color: dark.danger,
    });
  });

  it("mutes a footer without a tone", () => {
    content({
      sections: [{ id: "s", footer: "Applies to new chats.", rows: [] }],
    });
    expect(
      ink(first(nativeViews({ text: "Applies to new chats." }))),
    ).toMatchObject({
      color: dark.mutedText,
    });
  });

  it("refreshes when pulled", async () => {
    const onRefresh = jest.fn(() => Promise.resolve());
    const form = content({ sections: SECTIONS, onRefresh });
    expect(modifierOf(form, "refreshable")).toBeDefined();
    await actAsync(() => {
      fireModifierEvent(form, "refreshable", { id: "pull-1" });
    });
    expect(onRefresh).toHaveBeenCalledTimes(1);
  });

  it("shows progress instead of an empty state during the first load", () => {
    const view = content({ loading: true, empty: EMPTY });
    expect(viewsRenderedBy(Form)).toHaveLength(0);
    expect(modifierOf(view, "background")).toMatchObject({
      style: { color: dark.background },
    });
    expect(modifierOf(view, "frame")).toMatchObject({
      maxWidth: Infinity,
      maxHeight: Infinity,
    });
    expect(viewsRenderedBy(ProgressView)).toHaveLength(1);
    expect(nativeViews({ text: "No workspaces" })).toHaveLength(0);
  });

  it("shows progress during the first load of a form without an empty state", () => {
    content({ loading: true });
    expect(viewsRenderedBy(Form)).toHaveLength(0);
    expect(viewsRenderedBy(ProgressView)).toHaveLength(1);
  });

  it("keeps showing loaded sections while loading again", () => {
    content({ sections: SECTIONS, loading: true, empty: EMPTY });
    expect(viewsRenderedBy(Form)).not.toHaveLength(0);
    expect(viewsRenderedBy(ProgressView)).toHaveLength(0);
  });

  it("is an empty form with neither sections nor an empty state", () => {
    const form = content();
    expect(viewsRenderedBy(Form)).toContain(form);
  });

  it("centers the empty state: quiet symbol, title and description", () => {
    content({ empty: EMPTY });
    const symbol = first(nativeViews({ systemName: "server.rack" }));
    expect(modifierOf(symbol, "font")).toMatchObject({ size: 44 });
    expect(ink(symbol)).toMatchObject({ color: dark.subtleText });
    expect(modifierOf(symbol, "accessibilityHidden")).toMatchObject({
      hidden: true,
    });
    expect(ink(first(nativeViews({ text: "No workspaces" })))).toMatchObject({
      color: dark.text,
    });
    expect(
      ink(first(nativeViews({ text: "Create one to start." }))),
    ).toMatchObject({
      color: dark.mutedText,
    });
    expect(viewsRenderedBy(ProgressView)).toHaveLength(0);
    expect(viewsWithModifier("buttonStyle")).toHaveLength(0);
  });

  it("offers one prominent action in the empty state", () => {
    const onPress = jest.fn();
    content({
      empty: {
        title: "No workspaces",
        symbol: "server.rack",
        action: {
          title: "New workspace",
          symbol: "plus",
          onPress,
          testID: "new",
        },
      },
    });
    expect(nativeViews({ text: "Create one to start." })).toHaveLength(0);
    const action = screen.getByTestId("new");
    expect(modifierOf(action, "buttonStyle")).toMatchObject({
      style: "glassProminent",
    });
    expect(modifierOf(action, "buttonBorderShape")).toMatchObject({
      shape: "capsule",
    });
    expect(modifierOf(action, "tint")).toMatchObject({
      tint: { color: dark.primary },
    });
    expect(spokenAs("New workspace")).toEqual([action]);
    expect(nativeViews({ systemName: "plus" })).toHaveLength(1);
    expect(ink(first(nativeViews({ text: "New workspace" })))).toMatchObject({
      color: dark.primaryForeground,
    });
    fireEvent(action, "buttonPress");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("shows progress in place of a busy empty-state action", () => {
    content({
      empty: {
        ...EMPTY,
        action: {
          title: "Retry",
          onPress: jest.fn(),
          busy: true,
          testID: "retry",
        },
      },
    });
    const progress = screen.getByTestId("retry");
    expect(viewsRenderedBy(ProgressView)).toEqual([progress]);
    expect(modifierOf(progress, "accessibilityLabel")).toMatchObject({
      label: "Retry",
    });
    expect(nativeViews({ text: "Retry" })).toHaveLength(0);
  });
});

describe("NativeFormContent (iOS) props", () => {
  it("passes no test id it was not given", () => {
    const props: NativeFormProps = { sections: SECTIONS };
    render(
      <ThemeProvider initialMode="dark">
        <NativeFormContent {...props} />
      </ThemeProvider>,
    );
    const [form] = viewsRenderedBy(Form);
    expect(form && prop(form, "testID")).toBeUndefined();
  });
});
