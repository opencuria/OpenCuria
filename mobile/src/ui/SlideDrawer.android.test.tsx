import { BackHandler, Text } from "react-native";
import { render } from "@testing-library/react-native";
import { SlideDrawer } from "./SlideDrawer";
import { first, nativeViews } from "./testing.fixtures";
import { ThemeProvider } from "./theme";

function drawer(open: boolean) {
  const onClose = jest.fn();
  const view = render(
    <ThemeProvider initialMode="light">
      <SlideDrawer
        open={open}
        onOpen={jest.fn()}
        onClose={onClose}
        sidebar={<Text>Workspaces</Text>}
      >
        <Text>Chat</Text>
      </SlideDrawer>
    </ThemeProvider>,
  );
  return { onClose, view };
}

describe("SlideDrawer (Android)", () => {
  it("closes on the system back button while open and consumes it", () => {
    const listen = jest.spyOn(BackHandler, "addEventListener");
    const { onClose } = drawer(true);
    expect(listen).toHaveBeenCalledWith(
      "hardwareBackPress",
      expect.any(Function),
    );
    const [, handler] = listen.mock.lastCall ?? [];
    expect(handler?.({ type: "hardwareBackPress", timeStamp: 0 })).toBe(true);
    expect(onClose).toHaveBeenCalledTimes(1);
    listen.mockRestore();
  });

  it("leaves the back button alone while closed", () => {
    const listen = jest.spyOn(BackHandler, "addEventListener");
    drawer(false);
    expect(listen).not.toHaveBeenCalled();
    listen.mockRestore();
  });

  it("stops listening when it closes", () => {
    const remove = jest.fn();
    const listen = jest
      .spyOn(BackHandler, "addEventListener")
      .mockReturnValue({ remove });
    const onClose = jest.fn();
    const element = (open: boolean) => (
      <ThemeProvider initialMode="light">
        <SlideDrawer
          open={open}
          onOpen={jest.fn()}
          onClose={onClose}
          sidebar={null}
        >
          <Text>Chat</Text>
        </SlideDrawer>
      </ThemeProvider>
    );
    const view = render(element(true));
    view.rerender(element(false));
    expect(remove).toHaveBeenCalledTimes(1);
    expect(listen).toHaveBeenCalledTimes(1);
    listen.mockRestore();
  });

  it("rounds the open chat card with Material corners", () => {
    drawer(true);
    expect(
      first(nativeViews({ importantForAccessibility: "no-hide-descendants" })),
    ).toHaveAnimatedStyle({ borderRadius: 24 });
  });
});
