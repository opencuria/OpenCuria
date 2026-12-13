import { Text } from "react-native";
import { fireEvent, render, screen } from "@testing-library/react-native";
import { ModalFrame } from "./ModalFrame";
import type { ModalFrameProps } from "./ModalFrame.types";
import {
  fireModifierEvent,
  first,
  modifierOf,
  nativeViews,
  prop,
  toolbarPlacements,
  viewsWithModifier,
} from "./testing.fixtures";
import { ThemeProvider, getTheme } from "./theme";

// The app's tests replace the frame; this one renders Expo UI's SwiftUI views
// (its toolbar comes from ModalToolbar.ios, a form from FormContent.ios).
jest.unmock("./ModalFrame");

function frame(props: Partial<ModalFrameProps> = {}) {
  const element = (extra: Partial<ModalFrameProps>) => (
    <ThemeProvider initialMode="dark">
      <ModalFrame title="Files" {...props} {...extra}>
        <Text>Body</Text>
      </ModalFrame>
    </ThemeProvider>
  );
  const view = render(element({}));
  return {
    rerender: (extra: Partial<ModalFrameProps>) => {
      view.rerender(element(extra));
    },
  };
}

/** The bar (SwiftUI Toolbar), which carries the title modifiers. */
function bar() {
  return first(viewsWithModifier("navigationTitle"));
}

function modifier(type: string) {
  return modifierOf(bar(), type);
}

describe("ModalFrame (iOS)", () => {
  it("shows React Native content under an inline title on the theme's canvas", () => {
    frame();
    expect(screen.getByText("Body")).toBeTruthy();
    expect(modifier("navigationTitle")).toMatchObject({ title: "Files" });
    expect(modifier("navigationBarTitleDisplayMode")).toMatchObject({
      displayMode: "inline",
    });
    const dark = getTheme("dark");
    expect(first(nativeViews({ seedColor: dark.primary })).props).toMatchObject(
      {
        colorScheme: "dark",
        style: { flex: 1, backgroundColor: dark.background },
      },
    );
  });

  it("collapses a large title for collections", () => {
    frame({ largeTitle: true });
    expect(modifier("navigationBarTitleDisplayMode")).toMatchObject({
      displayMode: "large",
    });
  });

  it("centers a two-line title inline when there is a subtitle", () => {
    frame({ largeTitle: true, subtitle: "src/app" });
    expect(modifier("navigationTitle")).toMatchObject({ title: "" });
    expect(modifier("navigationBarTitleDisplayMode")).toMatchObject({
      displayMode: "inline",
    });
    expect(toolbarPlacements()).toEqual(["principal"]);
    expect(nativeViews({ text: "Files" })).toHaveLength(1);
    expect(nativeViews({ text: "src/app" })).toHaveLength(1);
  });

  it("closes from a leading close button", () => {
    const onClose = jest.fn();
    frame({ onClose });
    const close = first(nativeViews({ label: "Close" }));
    expect(close.props).toMatchObject({ role: "close", systemImage: "xmark" });
    fireEvent(close, "buttonPress");
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(toolbarPlacements()).toEqual(["topBarLeading"]);
  });

  it("has no toolbar items it was not given", () => {
    frame();
    expect(toolbarPlacements()).toEqual([]);
    expect(modifier("searchable")).toBeUndefined();
  });

  it("confirms with a prominent button, disabled or busy as asked", () => {
    const onPress = jest.fn();
    const { rerender } = frame({
      primaryAction: { title: "Save", onPress, testID: "save" },
    });
    expect(toolbarPlacements()).toEqual(["confirmationAction"]);
    expect(nativeViews({ text: "Save" })).toHaveLength(1);
    const save = screen.getByTestId("save");
    expect(prop(save, "modifiers")).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ $type: "disabled", disabled: false }),
        expect.objectContaining({ $type: "accessibilityLabel", label: "Save" }),
      ]),
    );
    fireEvent(save, "buttonPress");
    expect(onPress).toHaveBeenCalledTimes(1);
    rerender({
      primaryAction: { title: "Save", onPress, disabled: true, testID: "save" },
    });
    expect(prop(screen.getByTestId("save"), "modifiers")).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ $type: "disabled", disabled: true }),
      ]),
    );
    rerender({
      primaryAction: { title: "Save", onPress, busy: true, testID: "save" },
    });
    expect(screen.queryByTestId("save")).toBeNull();
  });

  it("shows an icon action as a primary toolbar button", () => {
    const onPress = jest.fn();
    frame({
      primaryAction: { title: "New workspace", symbol: "plus", onPress },
    });
    expect(toolbarPlacements()).toEqual(["primaryAction"]);
    const add = first(nativeViews({ label: "New workspace" }));
    expect(add).toHaveProp("systemImage", "plus");
    fireEvent(add, "buttonPress");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("disables an icon action as asked", () => {
    frame({
      primaryAction: {
        title: "New workspace",
        symbol: "plus",
        onPress: jest.fn(),
        disabled: true,
      },
    });
    expect(
      modifierOf(first(nativeViews({ label: "New workspace" })), "disabled"),
    ).toMatchObject({ disabled: true });
  });

  it("offers more actions in a trailing menu with the selection checked", () => {
    const onAction = jest.fn();
    frame({
      actions: [
        { id: "name", title: "By name", symbol: "textformat", selected: true },
        { id: "date", title: "By date", symbol: "calendar", selected: false },
      ],
      onAction,
    });
    expect(first(nativeViews({ label: "More" }))).toHaveProp(
      "systemImage",
      "ellipsis",
    );
    expect(first(nativeViews({ label: "By name" }))).toHaveProp(
      "systemImage",
      "checkmark",
    );
    const date = first(nativeViews({ label: "By date" }));
    expect(date).toHaveProp("systemImage", "calendar");
    fireEvent(date, "buttonPress");
    expect(onAction).toHaveBeenCalledWith("date");
  });

  it("has no menu without actions", () => {
    frame({ actions: [], onAction: jest.fn() });
    expect(nativeViews({ label: "More" })).toHaveLength(0);
  });

  it("searches from the bar and reports the user's text", () => {
    const onChange = jest.fn();
    frame({ search: { value: "", onChange, placeholder: "Search files" } });
    expect(modifier("searchable")).toMatchObject({ prompt: "Search files" });
    fireModifierEvent(bar(), "searchable", { text: "app" });
    expect(onChange).toHaveBeenCalledWith("app");
  });

  it("renders a form natively inside the stack instead of the content", () => {
    frame({
      form: {
        sections: [
          {
            id: "general",
            title: "General",
            rows: [{ id: "name", kind: "value", label: "Name", value: "Box" }],
          },
        ],
      },
    });
    expect(screen.queryByText("Body")).toBeNull();
    expect(nativeViews({ title: "General" })).toHaveLength(1);
  });
});
