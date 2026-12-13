import {
  FilledIconButton,
  FilledTonalButton,
  TextButton,
} from "@expo/ui/jetpack-compose";
import { Text } from "react-native";
import { fireEvent, render, screen } from "@testing-library/react-native";
import { Button, IconButton, NativeAction } from "./controls";
import {
  fireComposeModifierEvent,
  first,
  modifierOf,
  nativeViews,
  renderedBy,
  prop,
  viewsWithModifier,
} from "./testing.fixtures";
import { ThemeProvider, getTheme } from "./theme";

// The app's tests replace these controls; this one renders Expo UI's views.
jest.unmock("./controls");

const light = getTheme("light");

function wrap(element: React.ReactElement) {
  render(<ThemeProvider initialMode="light">{element}</ThemeProvider>);
}

/** The Material button (the view with a minimum size or a size modifier). */
function material() {
  return first(viewsWithModifier("semantics"));
}

describe("Button (Android)", () => {
  it("is a full-width tonal button in neutral colors that reports clicks", () => {
    const onPress = jest.fn();
    wrap(<Button title="Retry" onPress={onPress} testID="retry" />);
    const button = material();
    expect(renderedBy(button, FilledTonalButton)).toBe(true);
    expect(button.props).toMatchObject({
      enabled: true,
      colors: { containerColor: light.controlFill, contentColor: light.text },
    });
    expect(modifierOf(button, "fillMaxWidth")).toBeDefined();
    expect(modifierOf(button, "defaultMinSize")).toMatchObject({
      minHeight: 48,
    });
    expect(modifierOf(button, "semantics")).toMatchObject({
      contentDescription: "Retry",
    });
    expect(nativeViews({ text: "Retry" })).toHaveLength(1);
    expect(screen.getByTestId("retry")).toHaveStyle({ alignSelf: "stretch" });
    fireEvent(button, "buttonPressed");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("fills primary and danger buttons with the ink and the danger color", () => {
    wrap(<Button title="Create" variant="primary" />);
    expect(prop(material(), "colors")).toMatchObject({
      containerColor: light.primary,
      contentColor: light.primaryForeground,
      disabledContainerColor: light.controlFill,
    });
    wrap(<Button title="Delete" variant="danger" />);
    expect(prop(material(), "colors")).toMatchObject({
      containerColor: light.danger,
      contentColor: light.primaryForeground,
    });
  });

  it("draws ghost and outline buttons as transparent text buttons, outline in a hairline capsule", () => {
    wrap(<Button title="Skip" variant="ghost" testID="skip" />);
    expect(renderedBy(material(), TextButton)).toBe(true);
    expect(prop(material(), "colors")).toMatchObject({
      containerColor: "#00000000",
    });
    expect(screen.getByTestId("skip")).not.toHaveStyle({ borderWidth: 1 });
    wrap(<Button title="Edit" variant="outline" testID="edit" />);
    expect(screen.getByTestId("edit")).toHaveStyle({
      borderWidth: 1,
      borderColor: light.separator,
      borderRadius: 999,
    });
  });

  it("hugs its label when aligned on its own and keeps a taller hero height", () => {
    wrap(
      <Button title="Sign in" style={{ alignSelf: "center", minHeight: 56 }} />,
    );
    expect(modifierOf(material(), "fillMaxWidth")).toBeUndefined();
    expect(modifierOf(material(), "defaultMinSize")).toMatchObject({
      minHeight: 56,
    });
    expect(first(nativeViews({ matchContentsHorizontal: true }))).toBeTruthy();
    wrap(<Button title="Sign in" style={{ minHeight: 30 }} />);
    expect(modifierOf(material(), "defaultMinSize")).toMatchObject({
      minHeight: 48,
    });
  });

  it("disables while busy with an ellipsis, and while disabled", () => {
    wrap(<Button title="Save" busy accessibilityLabel="Save changes" />);
    expect(material()).toHaveProp("enabled", false);
    expect(nativeViews({ text: "Save…" })).toHaveLength(1);
    expect(modifierOf(material(), "semantics")).toMatchObject({
      contentDescription: "Save changes",
    });
    wrap(<Button title="Save" disabled />);
    expect(material()).toHaveProp("enabled", false);
  });
});

describe("IconButton (Android)", () => {
  it("lays React Native's icon over a transparent ripple button", () => {
    const onPress = jest.fn();
    wrap(
      <IconButton
        icon={<Text>⧉</Text>}
        label="Copy"
        onPress={onPress}
        testID="copy"
      />,
    );
    const button = material();
    expect(renderedBy(button, FilledIconButton)).toBe(false);
    expect(button.props).toMatchObject({
      enabled: true,
      colors: { containerColor: "#00000000", contentColor: light.text },
    });
    expect(modifierOf(button, "size")).toMatchObject({ width: 48, height: 48 });
    expect(modifierOf(button, "semantics")).toMatchObject({
      contentDescription: "Copy",
    });
    expect(screen.getByTestId("copy")).toHaveStyle({ width: 48, height: 48 });
    expect(first(nativeViews({ pointerEvents: "none" }))).toHaveStyle({
      opacity: 1,
    });
    fireEvent(button, "buttonPressed");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("fills a primary circle and dims a disabled icon", () => {
    wrap(
      <IconButton
        icon={<Text>↑</Text>}
        label="Send"
        tone="primary"
        size={36}
        disabled
      />,
    );
    const button = material();
    expect(renderedBy(button, FilledIconButton)).toBe(true);
    expect(button.props).toMatchObject({
      enabled: false,
      colors: {
        containerColor: light.primary,
        contentColor: light.primaryForeground,
      },
    });
    expect(modifierOf(button, "size")).toMatchObject({ width: 36, height: 36 });
    expect(first(nativeViews({ pointerEvents: "none" }))).toHaveStyle({
      opacity: 0.38,
    });
  });

  it("tints danger ripples and puts floating buttons on a neutral circle", () => {
    wrap(<IconButton icon={null} label="Delete" tone="danger" />);
    expect(prop(material(), "colors")).toMatchObject({
      contentColor: light.danger,
    });
    wrap(
      <IconButton
        icon={null}
        label="Latest"
        tone="floating"
        size={40}
        testID="latest"
      />,
    );
    expect(screen.getByTestId("latest")).toHaveStyle({
      borderRadius: 20,
      backgroundColor: light.surfaceMuted,
    });
  });
});

describe("NativeAction (Android)", () => {
  it("lays a transparent clickable surface over untouchable rich content", () => {
    const onPress = jest.fn();
    wrap(
      <NativeAction
        onPress={onPress}
        testID="file"
        accessibilityLabel="Open report"
      >
        <Text>report.pdf</Text>
      </NativeAction>,
    );
    const surface = material();
    expect(surface.props).toMatchObject({
      enabled: true,
      color: "transparent",
      clickable: true,
    });
    expect(modifierOf(surface, "combinedClickable")).toBeUndefined();
    expect(modifierOf(surface, "semantics")).toMatchObject({
      contentDescription: "Open report",
    });
    expect(first(nativeViews({ pointerEvents: "none" }))).toHaveTextContent(
      "report.pdf",
    );
    fireEvent(surface, "surfaceClick");
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("reports clicks and long clicks through a combined clickable", () => {
    const onPress = jest.fn();
    const onLongPress = jest.fn();
    wrap(
      <NativeAction onPress={onPress} onLongPress={onLongPress}>
        <Text>Step</Text>
      </NativeAction>,
    );
    const surface = first(viewsWithModifier("combinedClickable"));
    expect(prop(surface, "clickable")).toBe(false);
    fireComposeModifierEvent(surface, "combinedClickable", { event: "click" });
    expect(onPress).toHaveBeenCalledTimes(1);
    fireComposeModifierEvent(surface, "combinedClickable", {
      event: "longClick",
    });
    expect(onLongPress).toHaveBeenCalledTimes(1);
  });

  it("ignores clicks and long clicks while disabled", () => {
    const onPress = jest.fn();
    const onLongPress = jest.fn();
    wrap(
      <NativeAction disabled onPress={onPress} onLongPress={onLongPress}>
        <Text>Step</Text>
      </NativeAction>,
    );
    const surface = first(viewsWithModifier("combinedClickable"));
    expect(surface).toHaveProp("enabled", false);
    fireComposeModifierEvent(surface, "combinedClickable", { event: "click" });
    fireComposeModifierEvent(surface, "combinedClickable", {
      event: "longClick",
    });
    expect(onPress).not.toHaveBeenCalled();
    expect(onLongPress).not.toHaveBeenCalled();
  });
});
