import { Text } from "react-native";
import { fireEvent, render, screen } from "@testing-library/react-native";
import { ModalFrame } from "./ModalFrame";
import type { ModalFrameProps } from "./ModalFrame.types";
import { first, nativeViews, prop } from "./testing.fixtures";
import { ThemeProvider, getTheme } from "./theme";

// The app's tests replace the frame; this one renders the Android toolbar
// (ScreenToolbar.android) and its search field (SearchField.android).
jest.unmock("./ModalFrame");

/** Renders the frame; returns a reader of its toolbar. */
function frame(props: Partial<ModalFrameProps> = {}) {
  render(
    <ThemeProvider initialMode="dark">
      <ModalFrame title="Files" {...props}>
        <Text>Body</Text>
      </ModalFrame>
    </ThemeProvider>,
  );
  return { toolbar: () => first(nativeViews({ title: "Files" })) };
}

/** The search pill (a Compose TextField). */
function searchField() {
  return first(nativeViews({ singleLine: true }));
}

const dark = getTheme("dark");

describe("ModalFrame (Android)", () => {
  it("puts the system toolbar above the content on the chat's canvas", () => {
    const { toolbar } = frame();
    expect(screen.getByText("Body")).toBeTruthy();
    expect(toolbar().props).toMatchObject({
      subtitle: "",
      showClose: false,
      titleColor: dark.text,
      subtitleColor: dark.mutedText,
      surfaceColor: dark.background,
      tintColor: dark.text,
      menuItems: [],
    });
    expect(
      first(nativeViews({ style: expect.objectContaining({ flex: 1 }) })),
    ).toHaveStyle({
      backgroundColor: dark.background,
    });
    expect(nativeViews({ singleLine: true })).toHaveLength(0);
  });

  it("closes from the navigation icon and shows the subtitle", () => {
    const onClose = jest.fn();
    const { toolbar } = frame({ onClose, subtitle: "src/app" });
    expect(toolbar().props).toMatchObject({
      showClose: true,
      subtitle: "src/app",
    });
    expect(toolbar().props).not.toHaveProperty("navigationIcon");
    fireEvent(toolbar(), "close");
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("offers the actions in the overflow menu with checks and reports the chosen one", () => {
    const onAction = jest.fn();
    const { toolbar } = frame({
      actions: [
        { id: "name", title: "By name", selected: true },
        { id: "date", title: "By date" },
        { id: "size", title: "By size", disabled: true },
      ],
      onAction,
    });
    expect(prop(toolbar(), "menuItems")).toEqual([
      { id: "name", title: "By name", enabled: true, checked: true },
      { id: "date", title: "By date", enabled: true, checked: false },
      { id: "size", title: "By size", enabled: false, checked: false },
    ]);
    fireEvent(toolbar(), "menuAction", { nativeEvent: { id: "date" } });
    expect(onAction).toHaveBeenCalledWith("date");
  });

  it("searches in a monochrome pill below the toolbar", () => {
    const onChange = jest.fn();
    frame({ search: { value: "", onChange, placeholder: "Search files" } });
    const field = searchField();
    expect(field.props).toMatchObject({
      colors: {
        focusedContainerColor: dark.controlFill,
        focusedIndicatorColor: "#00000000",
        cursorColor: dark.text,
      },
      keyboardOptions: { imeAction: "search", autoCorrectEnabled: false },
    });
    expect(prop(field, "modifiers")).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          $type: "semantics",
          contentDescription: "Search files",
        }),
      ]),
    );
    expect(nativeViews({ text: "Search files" })).toHaveLength(1);
    expect(nativeViews({ slotName: "trailingIcon" })).toHaveLength(0);
    fireEvent(field, "valueChange", { nativeEvent: { text: "app" } });
    expect(onChange).toHaveBeenCalledWith("app");
  });

  it("clears a search with text from its trailing button", () => {
    const onChange = jest.fn();
    frame({ search: { value: "app", onChange, placeholder: "Search files" } });
    const clear = first(
      nativeViews({
        modifiers: [{ $type: "semantics", contentDescription: "Clear search" }],
      }),
    );
    fireEvent(clear, "buttonPressed");
    expect(onChange).toHaveBeenCalledWith("");
  });
});
