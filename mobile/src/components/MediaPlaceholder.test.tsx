import React from "react";
import { ActivityIndicator, Image } from "react-native";
import { fireEvent, render, screen } from "@testing-library/react-native";
import { ThemeProvider, getTheme } from "../ui/theme";
import {
  FILE_TRANSFER_MAX_BYTES,
  MEBIBYTE,
} from "@opencuria/chat-core/workspaceFiles";
import { MediaPlaceholder } from "./MediaPlaceholder";
import type { MediaPlaceholderState } from "./useWorkspaceMedia";

type Fixtures = typeof import("../ui/testing.fixtures");

jest.mock("lucide-react-native", () =>
  jest.requireActual<Fixtures>("../ui/testing.fixtures").lucideIconViews(),
);
jest.mock("expo-image", () =>
  jest.requireActual<Fixtures>("../ui/testing.fixtures").expoImage(),
);

const light = getTheme("light");
const TOO_LARGE = `Too large to show (max ${String(
  FILE_TRANSFER_MAX_BYTES / MEBIBYTE,
)} MB)`;

function placeholder(
  state: MediaPlaceholderState,
  props: Partial<React.ComponentProps<typeof MediaPlaceholder>> = {},
) {
  render(
    <ThemeProvider initialMode="light">
      <MediaPlaceholder
        state={state}
        kind="image"
        label="shot.png"
        style={{ width: 200 }}
        {...props}
      />
    </ThemeProvider>,
  );
}

const waiting = (thumbnailUrl = ""): MediaPlaceholderState => ({
  status: "tap",
  preview: { size: 2_500_000, thumbnailUrl },
});

describe("MediaPlaceholder", () => {
  it("loads a waiting picture on a tap and names its size", () => {
    const onLoad = jest.fn();
    placeholder(waiting(), { onLoad });
    fireEvent.press(
      screen.getByRole("button", { name: "Load image shot.png, 2.4 MB" }),
    );
    expect(onLoad).toHaveBeenCalled();
    expect(screen.getByText("2.4 MB")).toBeTruthy();
    // The download arrow, not the filled play triangle.
    expect(screen.UNSAFE_queryAllByProps({ fill: "#FFFFFF" })).toHaveLength(0);
  });

  it("plays a waiting video", () => {
    placeholder(waiting(), { kind: "video", onLoad: jest.fn() });
    expect(
      screen.getByRole("button", { name: "Play video shot.png, 2.4 MB" }),
    ).toBeTruthy();
    expect(
      screen.UNSAFE_getAllByProps({ fill: "#FFFFFF" }).length,
    ).toBeGreaterThan(0);
  });

  it("is no button without a way to load and hides the size when compact", () => {
    placeholder(waiting(), { compact: true });
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.getByLabelText("shot.png, 2.4 MB")).toBeTruthy();
    expect(screen.queryByText("2.4 MB")).toBeNull();
  });

  it("spins once tapped", () => {
    placeholder(
      { status: "loading", preview: { size: 10, thumbnailUrl: "" } },
      { onLoad: jest.fn() },
    );
    expect(screen.getByLabelText("Loading shot.png")).toBeTruthy();
    expect(screen.UNSAFE_getByType(ActivityIndicator)).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("says why a file is too large to show", () => {
    placeholder(
      { status: "too_large", preview: { size: 300_000_000, thumbnailUrl: "" } },
      { onLoad: jest.fn() },
    );
    expect(screen.getByLabelText(`shot.png: ${TOO_LARGE}`)).toBeTruthy();
    expect(screen.getByText(TOO_LARGE)).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("blurs the thumbnail and drops the neutral box once it shows", () => {
    placeholder(waiting("https://thumbs/a.jpg"), { compact: true });
    const frame = screen.getByLabelText("shot.png, 2.4 MB");
    expect(frame).toHaveStyle({ backgroundColor: light.surfaceMuted });
    const thumbnail = screen.UNSAFE_getByType(Image);
    expect(thumbnail.props).toMatchObject({
      source: { uri: "https://thumbs/a.jpg" },
      blurRadius: 4,
    });
    fireEvent(thumbnail, "load");
    expect(screen.getByLabelText("shot.png, 2.4 MB")).not.toHaveStyle({
      backgroundColor: light.surfaceMuted,
    });
  });

  it("does not try a failed thumbnail again", () => {
    placeholder(waiting("https://thumbs/a.jpg"));
    fireEvent(screen.UNSAFE_getByType(Image), "error");
    expect(screen.UNSAFE_queryByType(Image)).toBeNull();
    expect(screen.getByLabelText("shot.png, 2.4 MB")).toHaveStyle({
      backgroundColor: light.surfaceMuted,
    });
  });

  it("names a waiting file without a known size by its label", () => {
    placeholder({ status: "tap", preview: { size: -1, thumbnailUrl: "" } });
    expect(screen.getByLabelText("shot.png")).toBeTruthy();
  });
});
