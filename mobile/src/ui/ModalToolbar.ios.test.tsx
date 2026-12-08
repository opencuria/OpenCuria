import { fireEvent, render, screen } from "@testing-library/react-native";
import { Host, Text, VStack } from "@expo/ui/swift-ui";
import type { ModalPrimaryAction, ModalSearch } from "./ModalFrame.types";
import { ModalToolbarItems, useSearchModifiers } from "./ModalToolbar.ios";
import {
  fireModifierEvent,
  first,
  modifierOf,
  nativeViews,
  recordNativeStateWrites,
  toolbarPlacements,
  viewsWithModifier,
} from "./testing.fixtures";
import { ThemeProvider, getTheme } from "./theme";

const light = getTheme("light");

type ItemsProps = React.ComponentProps<typeof ModalToolbarItems>;

function items(props: ItemsProps) {
  render(
    <ThemeProvider initialMode="light">
      <Host>
        <ModalToolbarItems {...props} />
      </Host>
    </ThemeProvider>,
  );
}

function confirm(action: Partial<ModalPrimaryAction> = {}) {
  const onPress = jest.fn();
  items({
    primaryAction: { title: "Save", onPress, testID: "save", ...action },
  });
  return onPress;
}

/** A view searchable with the hook's modifiers. */
function Searchable({ search }: { search?: ModalSearch }) {
  return (
    <VStack testID="list" modifiers={useSearchModifiers(search)}>
      <Text>Files</Text>
    </VStack>
  );
}

function searchable(search?: ModalSearch) {
  const element = (next?: ModalSearch) => (
    <Host>
      <Searchable {...(next ? { search: next } : {})} />
    </Host>
  );
  const view = render(element(search));
  return {
    list: () => screen.getByTestId("list"),
    rerender: (next?: ModalSearch) => {
      view.rerender(element(next));
    },
  };
}

describe("ModalToolbarItems (iOS)", () => {
  it("has no items it was not given", () => {
    items({ actions: [], onAction: jest.fn() });
    expect(toolbarPlacements()).toEqual([]);
  });

  it("closes from a leading button that carries its own xmark", () => {
    const onClose = jest.fn();
    items({ onClose });
    expect(toolbarPlacements()).toEqual(["topBarLeading"]);
    const close = first(nativeViews({ label: "Close" }));
    expect(close.props).toMatchObject({ role: "close", systemImage: "xmark" });
    expect(modifierOf(close, "labelStyle")).toMatchObject({
      style: "iconOnly",
    });
    fireEvent(close, "buttonPress");
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("confirms with a liquid-glass capsule whose label sets its own ink", () => {
    const onPress = confirm();
    expect(toolbarPlacements()).toEqual(["confirmationAction"]);
    const save = screen.getByTestId("save");
    expect(modifierOf(save, "buttonStyle")).toMatchObject({
      style: "glassProminent",
    });
    expect(modifierOf(save, "tint")).toMatchObject({
      tint: { color: light.primary },
    });
    expect(modifierOf(save, "disabled")).toMatchObject({ disabled: false });
    expect(modifierOf(save, "accessibilityLabel")).toMatchObject({
      label: "Save",
    });
    expect(
      modifierOf(first(nativeViews({ text: "Save" })), "foregroundStyle"),
    ).toMatchObject({ style: { color: light.primaryForeground } });
    fireEvent(save, "buttonPress");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("leaves a disabled confirmation's label to the system", () => {
    confirm({ disabled: true });
    expect(modifierOf(screen.getByTestId("save"), "disabled")).toMatchObject({
      disabled: true,
    });
    expect(
      modifierOf(first(nativeViews({ text: "Save" })), "foregroundStyle"),
    ).toBeUndefined();
  });

  it("shows progress in place of a busy action", () => {
    confirm({ busy: true, symbol: "plus" });
    expect(screen.queryByTestId("save")).toBeNull();
    expect(nativeViews({ label: "Save" })).toHaveLength(0);
    expect(toolbarPlacements()).toEqual(["primaryAction"]);
  });

  it("puts an action with a symbol up as an icon-only primary button", () => {
    const onPress = confirm({ symbol: "plus", disabled: true });
    expect(toolbarPlacements()).toEqual(["primaryAction"]);
    const add = screen.getByTestId("save");
    expect(add.props).toMatchObject({ label: "Save", systemImage: "plus" });
    expect(modifierOf(add, "labelStyle")).toMatchObject({ style: "iconOnly" });
    expect(modifierOf(add, "disabled")).toMatchObject({ disabled: true });
    expect(modifierOf(add, "buttonStyle")).toBeUndefined();
    fireEvent(add, "buttonPress");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("lists more actions in a trailing menu that checks the selection", () => {
    const onAction = jest.fn();
    items({
      actions: [
        { id: "name", title: "By name", symbol: "textformat", selected: true },
        { id: "remove", title: "Remove", destructive: true },
      ],
      onAction,
    });
    expect(toolbarPlacements()).toEqual(["topBarTrailing"]);
    expect(first(nativeViews({ label: "More" })).props).toMatchObject({
      systemImage: "ellipsis",
    });
    expect(first(nativeViews({ label: "By name" }))).toHaveProp(
      "systemImage",
      "checkmark",
    );
    fireEvent(first(nativeViews({ label: "Remove" })), "buttonPress");
    expect(onAction).toHaveBeenCalledWith("remove");
  });

  it("lets a menu without a handler be chosen from", () => {
    items({ actions: [{ id: "name", title: "By name" }] });
    expect(() => {
      fireEvent(first(nativeViews({ label: "By name" })), "buttonPress");
    }).not.toThrow();
  });

  it("orders close, main action and menu as the bar shows them", () => {
    items({
      onClose: jest.fn(),
      primaryAction: { title: "Save", onPress: jest.fn() },
      actions: [{ id: "name", title: "By name" }],
    });
    expect(toolbarPlacements()).toEqual([
      "topBarLeading",
      "confirmationAction",
      "topBarTrailing",
    ]);
  });
});

describe("useSearchModifiers (iOS)", () => {
  it("adds no search without one", () => {
    const { list } = searchable();
    expect(viewsWithModifier("searchable")).toHaveLength(0);
    expect(modifierOf(list(), "searchable")).toBeUndefined();
  });

  it("searches with the placeholder as prompt and reports the user's text", () => {
    const writes = recordNativeStateWrites();
    const onChange = jest.fn();
    const { list, rerender } = searchable({
      value: "",
      onChange,
      placeholder: "Search files",
    });
    expect(modifierOf(list(), "searchable")).toMatchObject({
      prompt: "Search files",
    });
    fireModifierEvent(list(), "searchable", { text: "app" });
    expect(onChange).toHaveBeenCalledWith("app");
    rerender({ value: "app", onChange, placeholder: "Search files" });
    expect(writes()).toEqual([]);
  });

  it("replaces the bar's text when the search changes from outside", () => {
    const writes = recordNativeStateWrites();
    const onChange = jest.fn();
    const { rerender } = searchable({
      value: "app",
      onChange,
      placeholder: "Search files",
    });
    rerender({ value: "", onChange, placeholder: "Search files" });
    expect(writes()).toEqual([""]);
    expect(onChange).not.toHaveBeenCalled();
  });

  it("starts searching when a search appears later", () => {
    const onChange = jest.fn();
    const { list, rerender } = searchable();
    rerender({ value: "", onChange, placeholder: "Search files" });
    fireModifierEvent(list(), "searchable", { text: "src" });
    expect(onChange).toHaveBeenCalledWith("src");
  });
});
