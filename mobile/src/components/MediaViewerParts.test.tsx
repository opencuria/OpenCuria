import React from "react";
import { Image, ScrollView } from "react-native";
import { makeMutable } from "react-native-reanimated";
import { fireEvent, render, screen } from "@testing-library/react-native";
import { ThemeProvider } from "../ui/theme";
import type { MarkdownMedia } from "./markdownMedia";
import { ThumbnailStrip, ViewerPage } from "./MediaViewerParts";
import type { WorkspaceMediaState } from "./useWorkspaceMedia";

type Fixtures = typeof import("../ui/testing.fixtures");

jest.mock("lucide-react-native", () =>
  jest.requireActual<Fixtures>("../ui/testing.fixtures").lucideIconsHidden(),
);
jest.mock("expo-image", () =>
  jest.requireActual<Fixtures>("../ui/testing.fixtures").expoImage(),
);

const picture = (path: string, label = path): MarkdownMedia => ({
  kind: "image",
  path,
  label,
});

describe("ViewerPage", () => {
  function page(
    state: WorkspaceMediaState,
    item: MarkdownMedia = picture("/workspace/a.png", "a.png"),
  ) {
    const handlers = {
      onSize: jest.fn(),
      onRetry: jest.fn(),
      onDisplayError: jest.fn(),
    };
    render(
      <ThemeProvider>
        <ViewerPage
          item={item}
          state={state}
          position={2}
          width={300}
          height={500}
          zoom={{
            current: makeMutable(2),
            scale: makeMutable(1),
            offsetX: makeMutable(0),
            offsetY: makeMutable(0),
          }}
          {...handlers}
        />
      </ThemeProvider>,
    );
    return handlers;
  }

  it("shows a loaded picture at its place and reports its size", () => {
    const handlers = page({ status: "ready", uri: "file:///a.png" });
    const image = screen.getByLabelText("a.png");
    fireEvent(image, "load", { source: { width: 1200, height: 800 } });
    expect(handlers.onSize).toHaveBeenCalledWith(1200, 800);
    fireEvent(image, "error");
    expect(handlers.onDisplayError).toHaveBeenCalled();
    // The third page of a 300-point wide pager.
    expect(screen.root).toHaveStyle({ left: 600, width: 300, height: 500 });
  });

  it("reports no display error for a picture without a workspace file", () => {
    const handlers = page(
      { status: "ready", uri: "https://example.com/a.png" },
      {
        kind: "image",
        path: "",
        label: "web",
        uri: "https://example.com/a.png",
      },
    );
    expect(screen.getByLabelText("web")).not.toHaveProp("onError");
    expect(handlers.onDisplayError).not.toHaveBeenCalled();
  });

  it("offers to try again when a picture is unavailable", () => {
    const handlers = page({ status: "failed" });
    expect(screen.getByText("Image unavailable")).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "Try again" }));
    expect(handlers.onRetry).toHaveBeenCalled();
  });

  it("cannot retry a picture without a workspace file", () => {
    page(
      { status: "failed" },
      {
        kind: "image",
        path: "",
        label: "web",
        uri: "https://example.com/a.png",
      },
    );
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("shows a large picture's preview until it is loaded", () => {
    page({ status: "too_large", preview: { size: 3, thumbnailUrl: "" } });
    expect(screen.getByLabelText(/^a\.png: Too large to show/)).toBeTruthy();
  });

  it("spins while a picture loads", () => {
    page({ status: "loading" });
    expect(screen.queryByText("Image unavailable")).toBeNull();
    expect(screen.queryByLabelText("a.png")).toBeNull();
  });
});

describe("ThumbnailStrip", () => {
  const items = Array.from({ length: 12 }, (_, index) =>
    picture(`/workspace/${String(index)}.png`, `p${String(index)}`),
  );

  function strip(
    props: Partial<React.ComponentProps<typeof ThumbnailStrip>> = {},
  ) {
    const handlers = { onSelect: jest.fn(), onRangeChange: jest.fn() };
    const scrollTo = jest.spyOn(ScrollView.prototype, "scrollTo");
    scrollTo.mockClear();
    const tree = (index: number) => (
      <ThemeProvider>
        <ThumbnailStrip
          items={items}
          index={index}
          width={220}
          visible
          bottomInset={0}
          stateOf={(item) =>
            item.path === "/workspace/0.png"
              ? { status: "ready", uri: "file:///0.png" }
              : item.path === "/workspace/1.png"
                ? {
                    status: "tap",
                    preview: { size: 1, thumbnailUrl: "https://t/1.jpg" },
                  }
                : undefined
          }
          {...handlers}
          {...props}
        />
      </ThemeProvider>
    );
    const view = render(tree(props.index ?? 5));
    return {
      ...handlers,
      scrollTo,
      select: (index: number) => {
        view.rerender(tree(index));
      },
    };
  }

  afterEach(() => {
    jest.restoreAllMocks();
  });

  it("selects a picture from its preview", () => {
    const view = strip();
    expect(
      screen.getByRole("button", { name: "Show image 6 of 12, p5" }),
    ).toBeSelected();
    fireEvent.press(
      screen.getByRole("button", { name: "Show image 1 of 12, p0" }),
    );
    expect(view.onSelect).toHaveBeenCalledWith(0);
  });

  it("shows loaded pictures and blurred previews as thumbnails", () => {
    strip();
    const images = screen.UNSAFE_getAllByType(Image);
    expect(images).toHaveLength(2);
    expect(images[0]?.props).toMatchObject({
      source: { uri: "file:///0.png" },
    });
    expect(images[1]?.props).toMatchObject({
      source: { uri: "https://t/1.jpg" },
    });
  });

  it("opens centered on the shown picture and reports the visible range", () => {
    const view = strip();
    fireEvent(
      screen.getByTestId("image-preview-thumbnails"),
      "contentSizeChange",
      600,
      40,
    );
    // 44 points per preview: picture 5 at 220.
    expect(view.scrollTo).toHaveBeenCalledWith({ x: 220, animated: false });
    // A 220-point strip inset by 90 shows previews 2 to 7 at offset 220.
    expect(view.onRangeChange).toHaveBeenLastCalledWith([2, 7]);
    // Laid out again: placed only once.
    fireEvent(
      screen.getByTestId("image-preview-thumbnails"),
      "contentSizeChange",
      600,
      40,
    );
    expect(view.scrollTo).toHaveBeenCalledTimes(1);
  });

  it("scrolls to a newly shown picture and reports ranges only when they change", () => {
    const view = strip();
    fireEvent(
      screen.getByTestId("image-preview-thumbnails"),
      "contentSizeChange",
      600,
      40,
    );
    view.select(8);
    expect(view.scrollTo).toHaveBeenLastCalledWith({ x: 352, animated: true });
    const scroll = (x: number) => {
      fireEvent.scroll(screen.getByTestId("image-preview-thumbnails"), {
        nativeEvent: { contentOffset: { x, y: 0 } },
      });
    };
    scroll(0);
    expect(view.onRangeChange).toHaveBeenLastCalledWith([0, 2]);
    const calls = view.onRangeChange.mock.calls.length;
    scroll(1);
    expect(view.onRangeChange).toHaveBeenCalledTimes(calls);
    scroll(10_000);
    expect(view.onRangeChange).toHaveBeenLastCalledWith([225, 11]);
  });

  it("hides from touches and assistive technologies with the chrome", () => {
    strip({ visible: false });
    expect(
      screen.queryByRole("button", { name: "Show image 1 of 12, p0" }),
    ).toBeNull();
  });
});
