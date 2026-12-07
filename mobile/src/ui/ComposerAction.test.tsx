import { ActivityIndicator } from "react-native";
import { fireEvent, render, screen } from "@testing-library/react-native";
import { ArrowUp as Icon, type LucideProps } from "lucide-react-native";
import { ComposerAction, ComposerActionContent } from "./ComposerAction";
import { ThemeProvider, getTheme } from "./theme";

const mockIcons: LucideProps[] = [];
const icons = mockIcons;
jest.mock("lucide-react-native", () => {
  const { View: MockView } =
    jest.requireActual<typeof import("react-native")>("react-native");
  return {
    ArrowUp: (props: LucideProps) => {
      mockIcons.push(props);
      return <MockView testID="icon" />;
    },
  };
});

const light = getTheme("light");

function action(
  props: Partial<React.ComponentProps<typeof ComposerAction>> = {},
) {
  const onPress = jest.fn();
  render(
    <ThemeProvider initialMode="light">
      <ComposerAction label="Send" icon={Icon} onPress={onPress} {...props} />
    </ThemeProvider>,
  );
  return onPress;
}

/** The colored circle: the nearest host view around the icon. */
function circle() {
  let node = screen.getByTestId("icon").parent;
  while (node && typeof node.type !== "string") node = node.parent;
  if (!node) throw new Error("no view around the icon");
  return node;
}

beforeEach(() => {
  icons.length = 0;
});

describe("ComposerAction", () => {
  it("runs its action and fills the primary one with the ink", () => {
    const onPress = action({ primary: true });
    fireEvent.press(screen.getByRole("button", { name: "Send" }));
    expect(onPress).toHaveBeenCalled();
    expect(circle()).toHaveStyle({ backgroundColor: light.text, opacity: 1 });
    expect(icons.at(-1)).toMatchObject({
      color: light.background,
      size: 22,
      strokeWidth: 2.25,
      fill: "none",
    });
  });

  it("keeps a secondary action neutral and fades it while disabled", () => {
    const onPress = action({ disabled: true, iconSize: 13, filledIcon: true });
    const button = screen.getByRole("button", { name: "Send" });
    expect(button).toBeDisabled();
    fireEvent.press(button);
    expect(onPress).not.toHaveBeenCalled();
    expect(circle()).toHaveStyle({
      backgroundColor: light.controlFill,
      opacity: 0.38,
    });
    expect(icons.at(-1)).toMatchObject({
      color: light.mutedText,
      size: 13,
      strokeWidth: 2,
      fill: light.mutedText,
    });
  });

  it("dims a disabled primary action without fading it", () => {
    action({ primary: true, disabled: true });
    expect(circle()).toHaveStyle({
      backgroundColor: light.controlFill,
      opacity: 1,
    });
    expect(icons.at(-1)).toMatchObject({ color: light.subtleText });
  });

  it("shows a spinner while busy and ignores presses", () => {
    const onPress = action({ busy: true });
    const button = screen.getByRole("button", { name: "Send" });
    expect(button).toBeBusy();
    expect(screen.UNSAFE_getByType(ActivityIndicator)).toBeTruthy();
    expect(screen.queryByTestId("icon")).toBeNull();
    fireEvent.press(button);
    expect(onPress).not.toHaveBeenCalled();
  });

  it("still opens its menu by long press while unavailable", () => {
    const onLongPress = jest.fn();
    const onPress = action({
      disabled: true,
      onLongPress,
      accessibilityHint: "Hold to send later",
    });
    const button = screen.getByRole("button", { name: "Send" });
    expect(button).toBeEnabled();
    expect(button).toHaveProp("accessibilityHint", "Hold to send later");
    fireEvent.press(button);
    expect(onPress).not.toHaveBeenCalled();
    fireEvent(button, "longPress");
    expect(onLongPress).toHaveBeenCalled();
  });
});

describe("ComposerActionContent", () => {
  it("labels a capsule beside its icon", () => {
    render(
      <ThemeProvider initialMode="light">
        <ComposerActionContent icon={Icon} title="Commit" strokeWidth={3} />
      </ThemeProvider>,
    );
    expect(screen.getByText("Commit")).toHaveStyle({ color: light.mutedText });
    expect(circle()).toHaveStyle({ paddingHorizontal: 12 });
    expect(circle()).not.toHaveStyle({ width: 36 });
    expect(icons.at(-1)).toMatchObject({ size: 21, strokeWidth: 3 });
  });

  it("is a circle without a title", () => {
    render(
      <ThemeProvider initialMode="light">
        <ComposerActionContent icon={Icon} />
      </ThemeProvider>,
    );
    expect(circle()).toHaveStyle({ width: 36 });
  });
});
