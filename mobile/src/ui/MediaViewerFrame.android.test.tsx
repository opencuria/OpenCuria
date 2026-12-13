import { Text } from "react-native";
import { fireEvent, render, screen } from "@testing-library/react-native";
import { MediaViewerFrame } from "./MediaViewerFrame";
import type { MediaViewerFrameProps } from "./MediaViewerFrame.types";
import { first, nativeViews, prop } from "./testing.fixtures";
import { ThemeProvider, getTheme } from "./theme";

// The app's tests replace the frame; this one renders the Android toolbar.
jest.unmock("./MediaViewerFrame");

function frame(props: Partial<MediaViewerFrameProps> = {}) {
  const handlers = { onBack: jest.fn(), onShare: jest.fn() };
  render(
    <ThemeProvider initialMode="light">
      <MediaViewerFrame
        title="photo.png"
        chromeVisible
        {...handlers}
        {...props}
      >
        <Text>Picture</Text>
      </MediaViewerFrame>
    </ThemeProvider>,
  );
  return { ...handlers, toolbar: first(nativeViews({ title: "photo.png" })) };
}

describe("MediaViewerFrame (Android)", () => {
  it("floats the system toolbar with a back arrow and a share action", () => {
    const light = getTheme("light");
    const { toolbar } = frame();
    expect(screen.getByText("Picture")).toBeTruthy();
    expect(toolbar.props).toMatchObject({
      navigationIcon: "back",
      showClose: true,
      titleColor: light.text,
      surfaceColor: light.background,
      menuItems: [
        { id: "share", title: "Share", enabled: true, icon: "share" },
      ],
    });
  });

  it("goes back and shares; other toolbar actions do nothing", () => {
    const { toolbar, onBack, onShare } = frame();
    fireEvent(toolbar, "close");
    expect(onBack).toHaveBeenCalledTimes(1);
    fireEvent(toolbar, "menuAction", { nativeEvent: { id: "other" } });
    expect(onShare).not.toHaveBeenCalled();
    fireEvent(toolbar, "menuAction", { nativeEvent: { id: "share" } });
    expect(onShare).toHaveBeenCalledTimes(1);
  });

  it("disables sharing until the picture can be shared", () => {
    const { toolbar } = frame({ shareDisabled: true });
    expect(prop(toolbar, "menuItems")).toEqual([
      expect.objectContaining({ id: "share", enabled: false }),
    ]);
  });

  it("takes hidden chrome away from touches and assistive technology", () => {
    frame({ chromeVisible: false });
    const bar = first(nativeViews({ pointerEvents: "none" }));
    expect(bar).toHaveProp("accessibilityElementsHidden", true);
    expect(bar).toHaveProp("importantForAccessibility", "no-hide-descendants");
  });

  it("keeps visible chrome touchable", () => {
    frame();
    const bar = first(nativeViews({ pointerEvents: "auto" }));
    expect(bar).toHaveProp("accessibilityElementsHidden", false);
  });
});
