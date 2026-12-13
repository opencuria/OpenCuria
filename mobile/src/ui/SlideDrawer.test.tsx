import { Text } from "react-native";
import { GestureDetector } from "react-native-gesture-handler";
import { KeyboardController } from "react-native-keyboard-controller";
import { act, fireEvent, render, screen } from "@testing-library/react-native";
import { SlideDrawer, type SlideDrawerProps } from "./SlideDrawer";
import { callGesture, first, nativeViews, prop } from "./testing.fixtures";
import { ThemeProvider } from "./theme";

const NOW = new Date("2026-12-08T07:00:00Z").getTime();
const mockWindow = { width: 750, height: 1334, scale: 2, fontScale: 1 };
jest.mock("react-native/Libraries/Utilities/useWindowDimensions", () => ({
  __esModule: true,
  default: () => mockWindow,
}));

function drawer(props: Partial<SlideDrawerProps> = {}) {
  const handlers = { onOpen: jest.fn(), onClose: jest.fn() };
  const element = (extra: Partial<SlideDrawerProps>) => (
    <ThemeProvider initialMode="dark">
      <SlideDrawer
        open={false}
        {...handlers}
        sidebar={<Text>Workspaces</Text>}
        {...props}
        {...extra}
      >
        <Text>Chat</Text>
      </SlideDrawer>
    </ThemeProvider>
  );
  const view = render(element({}));
  const gesture = () =>
    prop(screen.UNSAFE_getByType(GestureDetector), "gesture");
  const manager = { fail: jest.fn(), activate: jest.fn() };
  const touches = (x: number, y: number, count = 1) => ({
    numberOfTouches: count,
    allTouches: Array.from({ length: count }, () => ({
      absoluteX: x,
      absoluteY: y,
    })),
  });
  return {
    ...handlers,
    manager,
    rerender: (extra: Partial<SlideDrawerProps>) => {
      view.rerender(element(extra));
    },
    down: (x: number, y: number, count = 1) => {
      callGesture(gesture(), "onTouchesDown", touches(x, y, count), manager);
    },
    move: (x: number, y: number) => {
      callGesture(gesture(), "onTouchesMove", touches(x, y), manager);
    },
    /** The claimed swipe follows the finger by `dx`, then lifts. */
    swipe: async (dx: number, velocityX = 0) => {
      callGesture(gesture(), "onStart", {});
      callGesture(gesture(), "onUpdate", { translationX: dx });
      callGesture(
        gesture(),
        "onFinalize",
        { translationX: dx, velocityX },
        true,
      );
      await settle();
    },
  };
}

/** Lets the gesture's JavaScript calls (microtasks) run. */
async function settle() {
  await act(async () => {
    await Promise.resolve();
  });
}

/** The sliding chat card (translated by the drawer's progress). */
function chatCard() {
  return first(nativeViews({ testID: "conversation-drawer" }));
}

beforeEach(() => {
  mockWindow.width = 750;
  jest.useFakeTimers({ doNotFake: ["queueMicrotask"], now: NOW });
  jest.mocked(KeyboardController.dismiss).mockClear();
});
afterEach(() => jest.useRealTimers());

describe("SlideDrawer", () => {
  it("keeps the closed sidebar out of reach and the chat in front", () => {
    drawer();
    const sidebar = chatCard();
    expect(sidebar).toHaveProp("pointerEvents", "none");
    expect(sidebar).toHaveProp("accessibilityElementsHidden", true);
    expect(sidebar).toHaveStyle({ width: 360 });
    expect(screen.getByText("Chat")).toBeTruthy();
    expect(screen.queryByTestId("drawer-scrim")).toBeNull();
  });

  it("leaves 72 points of the chat visible on a narrow phone", () => {
    mockWindow.width = 390;
    drawer();
    expect(chatCard()).toHaveStyle({ width: 318 });
  });

  it("opens beside the chat edge, hides the chat from assistive technology and closes from it", () => {
    const { onClose } = drawer({ open: true });
    expect(chatCard()).toHaveProp("pointerEvents", "auto");
    expect(chatCard()).toHaveProp("accessibilityElementsHidden", false);
    expect(
      first(nativeViews({ importantForAccessibility: "no-hide-descendants" })),
    ).toHaveTextContent("Chat");
    expect(KeyboardController.dismiss).toHaveBeenCalled();
    fireEvent.press(screen.getByRole("button", { name: "Close sidebar" }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("rounds the open chat card with iOS corners", () => {
    drawer({ open: true });
    expect(
      first(nativeViews({ importantForAccessibility: "no-hide-descendants" })),
    ).toHaveAnimatedStyle({ borderRadius: 36 });
  });

  it("slides the chat aside when opened from outside", () => {
    const { rerender } = drawer();
    rerender({ open: true });
    act(() => {
      jest.advanceTimersByTime(2000);
    });
    expect(screen.getByTestId("drawer-scrim")).toBeTruthy();
    expect(KeyboardController.dismiss).toHaveBeenCalledTimes(1);
  });

  it("claims a horizontal swipe toward the closed or open state", () => {
    const closed = drawer();
    closed.down(10, 300);
    closed.move(25, 302);
    expect(closed.manager.activate).toHaveBeenCalledTimes(1);

    const backwards = drawer();
    backwards.down(100, 300);
    backwards.move(85, 300);
    expect(backwards.manager.fail).toHaveBeenCalledTimes(1);

    const open = drawer({ open: true });
    open.down(300, 300);
    open.move(285, 300);
    expect(open.manager.activate).toHaveBeenCalledTimes(1);
  });

  it("leaves vertical scrolls, holds and second fingers to others", () => {
    const vertical = drawer();
    vertical.down(10, 300);
    vertical.move(12, 320);
    expect(vertical.manager.fail).toHaveBeenCalledTimes(1);

    const hold = drawer();
    hold.down(10, 300);
    jest.advanceTimersByTime(251);
    hold.move(30, 300);
    expect(hold.manager.fail).toHaveBeenCalledTimes(1);

    const twoFingers = drawer();
    twoFingers.down(10, 300, 2);
    expect(twoFingers.manager.fail).toHaveBeenCalledTimes(1);

    const slight = drawer();
    slight.down(10, 300);
    slight.move(18, 300);
    expect(slight.manager.activate).not.toHaveBeenCalled();
    expect(slight.manager.fail).not.toHaveBeenCalled();

    // Past the slop but too diagonal: it keeps waiting.
    const diagonal = drawer();
    diagonal.down(10, 300);
    diagonal.move(22, 309);
    expect(diagonal.manager.activate).not.toHaveBeenCalled();
    expect(diagonal.manager.fail).not.toHaveBeenCalled();
  });

  it("opens past halfway or on a fling and dismisses the keyboard while swiping", async () => {
    const halfway = drawer();
    halfway.down(10, 300);
    await halfway.swipe(200);
    expect(halfway.onOpen).toHaveBeenCalledTimes(1);
    expect(KeyboardController.dismiss).toHaveBeenCalled();

    const short = drawer();
    short.down(10, 300);
    await short.swipe(100);
    expect(short.onClose).toHaveBeenCalledTimes(1);
    expect(short.onOpen).not.toHaveBeenCalled();

    const fling = drawer();
    fling.down(10, 300);
    await fling.swipe(60, 900);
    expect(fling.onOpen).toHaveBeenCalledTimes(1);
  });

  it("closes from the open state on a swipe or fling back", async () => {
    const back = drawer({ open: true });
    back.down(300, 300);
    await back.swipe(-200);
    expect(back.onClose).toHaveBeenCalledTimes(1);

    const flingBack = drawer({ open: true });
    flingBack.down(300, 300);
    await flingBack.swipe(-40, -900);
    expect(flingBack.onClose).toHaveBeenCalledTimes(1);
  });

  it("settles nothing for a touch that never became a swipe", async () => {
    const { onOpen, onClose, manager, down } = drawer();
    down(10, 300);
    callGesture(
      prop(screen.UNSAFE_getByType(GestureDetector), "gesture"),
      "onTouchesUp",
      {},
      manager,
    );
    expect(manager.fail).toHaveBeenCalledTimes(1);
    callGesture(
      prop(screen.UNSAFE_getByType(GestureDetector), "gesture"),
      "onFinalize",
      { translationX: 0, velocityX: 0 },
      false,
    );
    await settle();
    expect(onOpen).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
  });
});
