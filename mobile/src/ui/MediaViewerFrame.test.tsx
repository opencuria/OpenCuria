import { Text } from "react-native";
import { fireEvent, render, screen } from "@testing-library/react-native";
import { MediaViewerFrame } from "./MediaViewerFrame";
import type { MediaViewerFrameProps } from "./MediaViewerFrame.types";
import { field, first, nativeViews, prop } from "./testing.fixtures";
import { ThemeProvider, getTheme } from "./theme";

// The app's tests replace the frame; this one renders the native stack
// (and the real navigation colors of NativeScreen).
jest.unmock("./MediaViewerFrame");
jest.unmock("./NativeScreen");

function frame(props: Partial<MediaViewerFrameProps> = {}) {
  const handlers = { onBack: jest.fn(), onShare: jest.fn() };
  const element = (extra: Partial<MediaViewerFrameProps>) => (
    <ThemeProvider initialMode="dark">
      <MediaViewerFrame
        title="photo.png"
        chromeVisible
        {...handlers}
        {...extra}
      >
        <Text>Picture</Text>
      </MediaViewerFrame>
    </ThemeProvider>
  );
  const view = render(element(props));
  const header = () => first(nativeViews({ title: "photo.png" }));
  /** Presses a bar item the way UIKit reports it. */
  const press = (side: "Left" | "Right") => {
    const items = prop(header(), `header${side}BarButtonItems`);
    const buttonId = Array.isArray(items) ? field(items[0], "buttonId") : null;
    fireEvent(header(), "pressHeaderBarButtonItem", {
      nativeEvent: { buttonId },
    });
  };
  return {
    ...handlers,
    header,
    press,
    rerender: (extra: Partial<MediaViewerFrameProps>) => {
      view.rerender(element(extra));
    },
  };
}

describe("MediaViewerFrame (iOS)", () => {
  it("floats a transparent bar with the title above the picture", () => {
    const { header } = frame();
    expect(screen.getByText("Picture")).toBeTruthy();
    expect(header().props).toMatchObject({
      translucent: true,
      hidden: false,
      color: getTheme("dark").text,
      // Systems before iOS 26 blur the bar (the test renderer reports an
      // older iOS); liquid glass needs no blur.
      blurEffect: "systemChromeMaterial",
    });
  });

  it("goes back and shares from the bar's items", () => {
    const { header, press, onBack, onShare } = frame();
    expect(prop(header(), "headerLeftBarButtonItems")).toEqual([
      expect.objectContaining({
        title: "Back",
        icon: { type: "sfSymbol", name: "chevron.left" },
      }),
    ]);
    expect(prop(header(), "headerRightBarButtonItems")).toEqual([
      expect.objectContaining({
        title: "Share",
        icon: { type: "sfSymbol", name: "square.and.arrow.up" },
        disabled: false,
      }),
    ]);
    press("Left");
    expect(onBack).toHaveBeenCalledTimes(1);
    press("Right");
    expect(onShare).toHaveBeenCalledTimes(1);
  });

  it("disables sharing until the picture can be shared", () => {
    const { header } = frame({ shareDisabled: true });
    expect(prop(header(), "headerRightBarButtonItems")).toEqual([
      expect.objectContaining({ title: "Share", disabled: true }),
    ]);
  });

  it("hides the bar with the chrome and calls the latest handlers", () => {
    const { header, press, rerender } = frame();
    const onBack = jest.fn();
    rerender({ chromeVisible: false, onBack });
    expect(prop(header(), "hidden")).toBe(true);
    press("Left");
    expect(onBack).toHaveBeenCalledTimes(1);
  });
});
