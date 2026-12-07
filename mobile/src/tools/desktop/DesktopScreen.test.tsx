import { createRef } from "react";
import { fireEvent, render, screen } from "@testing-library/react-native";
import {
  DesktopScreen,
  type DesktopScreenHandle,
  type DesktopScreenProps,
} from "./DesktopScreen";
import { testViewport } from "./desktopViewport.fixtures";

const mockClearSharedCookies = jest.fn(() => Promise.resolve());
jest.mock("../../apps/appRuntime", () => ({
  clearSharedCookies: () => mockClearSharedCookies(),
}));

const mockInjected: string[] = [];
jest.mock("react-native-webview", () => {
  const { forwardRef, useImperativeHandle } =
    jest.requireActual<typeof import("react")>("react");
  const { View } =
    jest.requireActual<typeof import("react-native")>("react-native");
  return {
    WebView: forwardRef(function MockWebView(
      props: Record<string, unknown>,
      ref: React.Ref<unknown>,
    ) {
      useImperativeHandle(ref, () => ({
        injectJavaScript: (script: string) => mockInjected.push(script),
      }));
      return <View testID="desktop-webview" {...props} />;
    }),
  };
});

const URL = "https://curia.test/ws/desktop/ws/?ticket=1";

function renderScreen(props: Partial<DesktopScreenProps> = {}) {
  const handlers = {
    onMessage: jest.fn(),
    onLoadEnd: jest.fn(),
    onLoadError: jest.fn(),
    onTapAt: jest.fn(),
    onZoomChange: jest.fn(),
  };
  const ref = createRef<DesktopScreenHandle>();
  const tree = render(
    <DesktopScreen
      ref={ref}
      viewport={testViewport()}
      framebuffer={{ width: 1000, height: 800 }}
      box={{ width: 500, height: 400 }}
      inset={false}
      visible
      cursor={null}
      showCursor={false}
      zoomable
      interactive
      url={URL}
      viewerKey="key-1"
      {...handlers}
      {...props}
    />,
  );
  return { ...handlers, ref, tree };
}

const page = () => screen.getByTestId("desktop-webview");

beforeEach(() => {
  mockInjected.length = 0;
  mockClearSharedCookies.mockClear();
});

describe("DesktopScreen", () => {
  it("loads the viewer page and passes on what it reports", () => {
    const handlers = renderScreen();
    expect(page().props).toMatchObject({ source: { uri: URL } });
    fireEvent(page(), "message", { nativeEvent: { data: '{"type":"x"}' } });
    fireEvent(page(), "loadEnd");
    expect(handlers.onMessage).toHaveBeenCalledWith('{"type":"x"}');
    expect(handlers.onLoadEnd).toHaveBeenCalledTimes(1);
    for (const failure of [
      "error",
      "httpError",
      "renderProcessGone",
      "contentProcessDidTerminate",
    ])
      fireEvent(page(), failure);
    expect(handlers.onLoadError).toHaveBeenCalledTimes(4);
  });

  it("keeps the page on this desktop's route", () => {
    renderScreen();
    const allow = page().props["onShouldStartLoadWithRequest"] as (request: {
      url: string;
    }) => boolean;
    expect(allow({ url: URL })).toBe(true);
    expect(allow({ url: "https://evil.example/" })).toBe(false);
  });

  it("injects scripts into the page through its handle", () => {
    const { ref } = renderScreen();
    ref.current?.inject("move()");
    expect(mockInjected).toEqual(["move()"]);
  });

  it("shows no page without a ticket and the default arrow until a cursor image arrives", () => {
    renderScreen({ url: "", showCursor: true });
    expect(screen.queryByTestId("desktop-webview")).toBeNull();
    expect(screen.getByTestId("desktop-cursor")).toBeTruthy();
    screen.rerender(
      <DesktopScreen
        viewport={testViewport()}
        framebuffer={{ width: 1000, height: 800 }}
        box={{ width: 500, height: 400 }}
        inset
        visible={false}
        cursor={{
          uri: "data:image/png;base64,AA",
          width: 64,
          height: 32,
          hotX: 4,
          hotY: 2,
        }}
        showCursor
        zoomable={false}
        interactive={false}
        url=""
        viewerKey="key-2"
        onMessage={jest.fn()}
        onLoadEnd={jest.fn()}
        onLoadError={jest.fn()}
        onTapAt={jest.fn()}
        onZoomChange={jest.fn()}
      />,
    );
    const image = screen.getByTestId("desktop-cursor");
    // The longest side is scaled to 26 points.
    expect(image).toHaveStyle({ width: 26, height: 13 });
  });

  it("clears the shared cookies when it closes", () => {
    const { tree } = renderScreen();
    expect(mockClearSharedCookies).not.toHaveBeenCalled();
    tree.unmount();
    expect(mockClearSharedCookies).toHaveBeenCalledTimes(1);
  });
});
