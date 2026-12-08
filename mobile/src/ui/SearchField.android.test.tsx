import { fireEvent, render } from "@testing-library/react-native";
import { fillMaxWidth } from "@expo/ui/jetpack-compose/modifiers";
import type { ModalSearch } from "./ModalFrame.types";
import { SearchField } from "./SearchField.android";
import {
  describedAs,
  first,
  modifiersOf,
  nativeViews,
  prop,
  recordNativeStateWrites,
} from "./testing.fixtures";
import { ThemeProvider, getTheme } from "./theme";

const light = getTheme("light");

type HostElement = ReturnType<typeof nativeViews>[number];
type FieldProps = Omit<React.ComponentProps<typeof SearchField>, "search">;

/**
 * The native component that renders a view, which a ref points at; Expo
 * gives it the native view's functions (`blur`, ...) on a device.
 */
function nativeComponentOf(view: HostElement): object {
  for (let node = view.parent; node; node = node.parent) {
    const instance: unknown = node.instance;
    if (typeof instance === "object" && instance && "getNativeRef" in instance)
      return instance;
  }
  throw new Error("Expected a native component.");
}

function searchField(
  search: Partial<ModalSearch> = {},
  props: FieldProps = {},
) {
  const onChange = jest.fn();
  const element = (value: string) => (
    <ThemeProvider initialMode="light">
      <SearchField
        search={{ onChange, placeholder: "Search plugins", ...search, value }}
        {...props}
      />
    </ThemeProvider>
  );
  const view = render(element(search.value ?? ""));
  return {
    onChange,
    field: () => first(nativeViews({ singleLine: true })),
    setValue: (value: string) => {
      view.rerender(element(value));
    },
  };
}

describe("SearchField (Android)", () => {
  it("is a monochrome pill below a toolbar that stays above the keyboard", () => {
    const { field } = searchField();
    expect(
      first(nativeViews({ ignoreSafeAreaKeyboardInsets: true })).props,
    ).toMatchObject({
      matchContentsVertical: true,
      colorScheme: "light",
      seedColor: light.seed,
    });
    expect(field().props).toMatchObject({
      colors: {
        focusedContainerColor: light.controlFill,
        unfocusedContainerColor: light.controlFill,
        unfocusedIndicatorColor: "#00000000",
        focusedTextColor: light.text,
        unfocusedPlaceholderColor: light.mutedText,
        focusedTrailingIconColor: light.mutedText,
      },
      textSelectionColors: {
        handleColor: light.text,
        backgroundColor: light.separator,
      },
      keyboardOptions: { capitalization: "none", imeAction: "search" },
    });
    expect(modifiersOf(field())).toEqual([
      { $type: "fillMaxWidth" },
      { $type: "padding", start: 16, top: 4, end: 16, bottom: 8 },
      { $type: "semantics", contentDescription: "Search plugins" },
    ]);
    expect(prop(field(), "autoFocus")).toBeUndefined();
    expect(nativeViews({ text: "Search plugins" })).toHaveLength(1);
  });

  it("takes the caller's size, spoken name and focus", () => {
    const { field } = searchField(
      {},
      {
        accessibilityLabel: "Search chats",
        autoFocus: true,
        modifiers: [fillMaxWidth()],
      },
    );
    expect(modifiersOf(field())).toEqual([
      { $type: "fillMaxWidth" },
      { $type: "semantics", contentDescription: "Search chats" },
    ]);
    expect(field()).toHaveProp("autoFocus", true);
  });

  it("reports the user's edits without writing them back", () => {
    const writes = recordNativeStateWrites();
    const { field, onChange, setValue } = searchField();
    fireEvent(field(), "valueChange", { nativeEvent: { text: "git" } });
    expect(onChange).toHaveBeenCalledWith("git");
    setValue("git");
    expect(writes()).toEqual([]);
  });

  it("replaces its text when the search changes from outside", () => {
    const writes = recordNativeStateWrites();
    const { setValue } = searchField({ value: "git" });
    setValue("");
    expect(writes()).toEqual([""]);
  });

  it("clears its text and the search from the trailing button", () => {
    const writes = recordNativeStateWrites();
    const { onChange } = searchField({ value: "git" });
    fireEvent(first(describedAs("Clear search")), "buttonPressed");
    expect(writes()).toEqual([""]);
    expect(onChange).toHaveBeenCalledWith("");
  });

  it("has no clear button while empty", () => {
    searchField();
    expect(describedAs("Clear search")).toHaveLength(0);
    expect(nativeViews({ slotName: "trailingIcon" })).toHaveLength(0);
  });

  it("puts the keyboard away on the search key without reporting a change", () => {
    const { field, onChange } = searchField({ value: "git" });
    const blur = jest.fn(() => Promise.resolve());
    Reflect.set(nativeComponentOf(field()), "blur", blur);
    fireEvent(field(), "keyboardAction", {
      nativeEvent: { action: "search", value: "git" },
    });
    expect(blur).toHaveBeenCalledTimes(1);
    expect(onChange).not.toHaveBeenCalled();
  });
});
