import { Text, View } from "react-native";
import { fireEvent, render, screen } from "@testing-library/react-native";
import { Button, IconButton, NativeAction } from "./controls";
import { statusColor } from "./statusColors";
import {
  fireModifierEvent,
  first,
  modifierOf,
  nativeViews,
  prop,
  viewsWithModifier,
} from "./testing.fixtures";
import { ThemeProvider, getTheme } from "./theme";

// The app's tests replace these controls; this one renders Expo UI's views.
jest.unmock("./controls");

const dark = getTheme("dark");

function wrap(element: React.ReactElement) {
  render(<ThemeProvider initialMode="dark">{element}</ThemeProvider>);
}

/** The SwiftUI button (the view with a button style). */
function swiftButton() {
  return first(viewsWithModifier("buttonStyle"));
}

describe("Button (iOS)", () => {
  it("is a large bordered button spanning its row that reports presses", () => {
    const onPress = jest.fn();
    wrap(
      <Button
        title="Retry"
        symbol="arrow.clockwise"
        onPress={onPress}
        testID="retry"
      />,
    );
    const button = swiftButton();
    expect(button.props).toMatchObject({
      label: "Retry",
      systemImage: "arrow.clockwise",
      testID: "retry",
    });
    expect(prop(button, "role")).toBeUndefined();
    expect(modifierOf(button, "buttonStyle")).toMatchObject({
      style: "bordered",
    });
    expect(modifierOf(button, "controlSize")).toMatchObject({ size: "large" });
    expect(modifierOf(button, "frame")).toMatchObject({
      maxWidth: Infinity,
      minHeight: 44,
    });
    expect(modifierOf(button, "tint")).toMatchObject({
      tint: { color: dark.primary },
    });
    expect(modifierOf(button, "disabled")).toMatchObject({ disabled: false });
    expect(modifierOf(button, "accessibilityLabel")).toMatchObject({
      label: "Retry",
    });
    expect(modifierOf(button, "buttonBorderShape")).toBeUndefined();
    fireEvent(button, "buttonPress");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("hugs its label when aligned on its own, compact and capsule-shaped as asked", () => {
    wrap(
      <Button
        title="Open"
        compact
        shape="capsule"
        style={{ alignSelf: "center" }}
      />,
    );
    const button = swiftButton();
    expect(modifierOf(button, "frame")).toEqual(
      expect.objectContaining({ minHeight: 44 }),
    );
    expect(modifierOf(button, "frame")).not.toHaveProperty("maxWidth");
    expect(modifierOf(button, "controlSize")).toMatchObject({
      size: "regular",
    });
    expect(modifierOf(button, "buttonBorderShape")).toMatchObject({
      shape: "capsule",
    });
    expect(first(nativeViews({ matchContentsHorizontal: true }))).toHaveStyle({
      alignSelf: "center",
    });
  });

  it("fills a primary button with the ink and draws its own label", () => {
    wrap(<Button title="Create" symbol="plus" variant="primary" />);
    const button = swiftButton();
    expect(modifierOf(button, "buttonStyle")).toMatchObject({
      style: "borderedProminent",
    });
    expect(prop(button, "label")).toBeUndefined();
    const title = first(nativeViews({ text: "Create" }));
    expect(modifierOf(title, "foregroundStyle")).toMatchObject({
      style: { color: dark.primaryForeground },
    });
    expect(nativeViews({ systemName: "plus" })).toHaveLength(1);
  });

  it("marks a danger button destructive in the system red", () => {
    wrap(<Button title="Delete" variant="danger" />);
    const button = swiftButton();
    expect(button).toHaveProp("role", "destructive");
    expect(modifierOf(button, "buttonStyle")).toMatchObject({
      style: "borderedProminent",
    });
    expect(modifierOf(button, "tint")).toMatchObject({
      tint: { color: statusColor("critical", dark) },
    });
  });

  it("is borderless as ghost and bordered as outline", () => {
    wrap(<Button title="Skip" variant="ghost" />);
    expect(modifierOf(swiftButton(), "buttonStyle")).toMatchObject({
      style: "borderless",
    });
    wrap(<Button title="Edit" variant="outline" />);
    expect(modifierOf(swiftButton(), "buttonStyle")).toMatchObject({
      style: "bordered",
    });
  });

  it("blocks while busy with an ellipsis, and while disabled", () => {
    wrap(<Button title="Save" busy accessibilityLabel="Save changes" />);
    expect(swiftButton()).toHaveProp("label", "Save…");
    expect(modifierOf(swiftButton(), "disabled")).toMatchObject({
      disabled: true,
    });
    expect(modifierOf(swiftButton(), "accessibilityLabel")).toMatchObject({
      label: "Save changes",
    });
    wrap(<Button title="Save" variant="primary" disabled />);
    expect(modifierOf(swiftButton(), "disabled")).toMatchObject({
      disabled: true,
    });
    expect(
      modifierOf(first(nativeViews({ text: "Save" })), "foregroundStyle"),
    ).toBeUndefined();
  });
});

describe("IconButton (iOS)", () => {
  it("draws a borderless circular symbol named by its label", () => {
    const onPress = jest.fn();
    wrap(
      <IconButton
        symbol="doc.on.doc"
        label="Copy"
        onPress={onPress}
        testID="copy"
      />,
    );
    const button = swiftButton();
    expect(button.props).toMatchObject({
      label: "Copy",
      systemImage: "doc.on.doc",
    });
    expect(modifierOf(button, "buttonStyle")).toMatchObject({
      style: "borderless",
    });
    expect(modifierOf(button, "buttonBorderShape")).toMatchObject({
      shape: "circle",
    });
    expect(modifierOf(button, "labelStyle")).toMatchObject({
      style: "iconOnly",
    });
    expect(modifierOf(button, "frame")).toMatchObject({
      minWidth: 44,
      minHeight: 44,
    });
    expect(modifierOf(button, "tint")).toMatchObject({
      tint: { color: dark.primary },
    });
    expect(modifierOf(button, "accessibilityLabel")).toMatchObject({
      label: "Copy",
    });
    expect(modifierOf(button, "accessibilityHint")).toBeUndefined();
    expect(modifierOf(button, "font")).toBeUndefined();
    expect(first(nativeViews({ testID: "copy" }))).toBe(button);
    fireEvent(button, "buttonPress");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("draws the symbol itself on a filled ink circle", () => {
    wrap(
      <IconButton symbol="arrow.up" label="Send" tone="primary" size={36} />,
    );
    const button = swiftButton();
    expect(prop(button, "label")).toBeUndefined();
    expect(prop(button, "systemImage")).toBeUndefined();
    expect(modifierOf(button, "buttonStyle")).toMatchObject({
      style: "borderedProminent",
    });
    const symbol = first(nativeViews({ systemName: "arrow.up" }));
    expect(modifierOf(symbol, "foregroundStyle")).toMatchObject({
      style: { color: dark.primaryForeground },
    });
    expect(first(nativeViews({ seedColor: dark.primary }))).toHaveStyle({
      width: 44,
      height: 44,
    });
  });

  it("dims a disabled filled symbol and grows the host for large sizes", () => {
    wrap(
      <IconButton
        symbol="stop.fill"
        label="Stop"
        tone="primary"
        size={56}
        disabled
      />,
    );
    expect(modifierOf(swiftButton(), "disabled")).toMatchObject({
      disabled: true,
    });
    expect(
      modifierOf(
        first(nativeViews({ systemName: "stop.fill" })),
        "foregroundStyle",
      ),
    ).toBeUndefined();
    expect(first(nativeViews({ seedColor: dark.primary }))).toHaveStyle({
      width: 56,
      height: 56,
    });
  });

  it("tints by tone and speaks a hint and a value", () => {
    wrap(
      <IconButton
        symbol="trash"
        label="Delete"
        tone="danger"
        accessibilityHint="Removes the file"
        accessibilityValue={{ text: "3 selected" }}
      />,
    );
    const button = swiftButton();
    expect(modifierOf(button, "tint")).toMatchObject({
      tint: { color: dark.danger },
    });
    expect(modifierOf(button, "accessibilityHint")).toMatchObject({
      hint: "Removes the file",
    });
    expect(modifierOf(button, "accessibilityValue")).toMatchObject({
      value: "3 selected",
    });
  });

  it("floats on glass in the text color and keeps quiet actions small and muted", () => {
    wrap(<IconButton symbol="chevron.down" label="Latest" tone="floating" />);
    expect(modifierOf(swiftButton(), "buttonStyle")).toMatchObject({
      style: "glass",
    });
    expect(modifierOf(swiftButton(), "tint")).toMatchObject({
      tint: { color: dark.text },
    });
    wrap(<IconButton symbol="doc.on.doc" label="Copy" tone="quiet" />);
    expect(modifierOf(swiftButton(), "tint")).toMatchObject({
      tint: { color: dark.mutedText },
    });
    expect(modifierOf(swiftButton(), "font")).toMatchObject({
      textStyle: "subheadline",
    });
  });

  it("hosts a custom icon when there is no symbol", () => {
    wrap(<IconButton icon={<Text>●</Text>} label="Record" />);
    expect(prop(swiftButton(), "label")).toBeUndefined();
    expect(screen.getByText("●")).toBeTruthy();
  });
});

describe("NativeAction (iOS)", () => {
  it("is a borderless full-width button around rich content", () => {
    const onPress = jest.fn();
    wrap(
      <NativeAction
        onPress={onPress}
        testID="file"
        style={{ padding: 8, margin: 2 }}
      >
        <View>
          <Text>report.pdf</Text>
        </View>
      </NativeAction>,
    );
    const button = first(nativeViews({ testID: "file" }));
    expect(modifierOf(button, "buttonStyle")).toMatchObject({
      style: "borderless",
    });
    expect(modifierOf(button, "disabled")).toMatchObject({ disabled: false });
    expect(modifierOf(button, "onLongPressGesture")).toBeUndefined();
    expect(modifierOf(button, "accessibilityLabel")).toBeUndefined();
    expect(first(nativeViews({ ignoreSafeArea: "all" }))).toHaveStyle({
      width: "100%",
    });
    expect(screen.getByText("report.pdf")).toBeTruthy();
    fireEvent(button, "buttonPress");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("fits its content, speaks its label and hint, and reports a long press", () => {
    const onLongPress = jest.fn();
    wrap(
      <NativeAction
        fitContent
        disabled
        onLongPress={onLongPress}
        accessibilityLabel="Show details"
        accessibilityHint="Opens the step"
        testID="step"
      >
        <Text>Step</Text>
      </NativeAction>,
    );
    const button = first(nativeViews({ testID: "step" }));
    expect(modifierOf(button, "disabled")).toMatchObject({ disabled: true });
    expect(modifierOf(button, "accessibilityLabel")).toMatchObject({
      label: "Show details",
    });
    expect(modifierOf(button, "accessibilityHint")).toMatchObject({
      hint: "Opens the step",
    });
    expect(
      prop(first(nativeViews({ ignoreSafeArea: "all" })), "style"),
    ).toBeUndefined();
    fireModifierEvent(button, "onLongPressGesture", {});
    expect(onLongPress).toHaveBeenCalledTimes(1);
  });
});
