import { Image, Modal } from "react-native";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react-native";
import { ThemeProvider } from "../ui/theme";
import type { MarkdownMedia } from "./markdownMedia";
import { MediaViewer } from "./MediaViewer";
import type { ChatMediaResolver } from "./useWorkspaceMedia";

type Fixtures = typeof import("../ui/testing.fixtures");

jest.mock("lucide-react-native", () =>
  jest.requireActual<Fixtures>("../ui/testing.fixtures").lucideIconsHidden(),
);
jest.mock("expo-image", () =>
  jest.requireActual<Fixtures>("../ui/testing.fixtures").expoImage(),
);

const picture = (name: string): MarkdownMedia => ({
  kind: "image",
  path: `/workspace/${name}.png`,
  label: name,
});
const items = [picture("one"), picture("two"), picture("three")];

async function viewer(
  index: number,
  options: {
    items?: readonly MarkdownMedia[];
    resolve?: ChatMediaResolver;
  } = {},
) {
  const onClose = jest.fn();
  const resolve =
    options.resolve ??
    jest.fn((path: string) => Promise.resolve(`file:///cache${path}`));
  render(
    <ThemeProvider>
      <MediaViewer
        gallery={{ items: options.items ?? items, index }}
        resolveMedia={resolve}
        scope="chat"
        onClose={onClose}
      />
    </ThemeProvider>,
  );
  // The resolver's answers update the viewer: let them arrive inside act.
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
  return { onClose, resolve };
}

const bar = () => screen.getByTestId("media-viewer-bar");
const title = (text: string) => within(bar()).getByText(text);
const stage = () => screen.getByRole("adjustable");
const action = (actionName: string) => {
  fireEvent(stage(), "accessibilityAction", { nativeEvent: { actionName } });
};

describe("MediaViewer", () => {
  it("opens on the tapped picture with its position", async () => {
    await viewer(1);
    expect(title("two")).toBeTruthy();
    expect(stage()).toHaveProp("accessibilityValue", { text: "2 of 3" });
    expect(
      screen.getByRole("button", {
        name: "Show image 2 of 3, two",
        selected: true,
      }),
    ).toBeTruthy();
    await waitFor(() => {
      expect(
        within(bar()).getByRole("button", { name: "Share" }),
      ).toBeEnabled();
    });
  });

  it("opens within the gallery for an index outside it", async () => {
    await viewer(9);
    expect(title("three")).toBeTruthy();
  });

  it("pages with VoiceOver and stops at the ends", async () => {
    await viewer(0);
    action("decrement");
    expect(title("one")).toBeTruthy();
    action("increment");
    expect(title("two")).toBeTruthy();
    action("increment");
    action("increment");
    expect(title("three")).toBeTruthy();
    action("decrement");
    expect(title("two")).toBeTruthy();
  });

  it("hides and shows its bars", async () => {
    await viewer(0);
    action("activate");
    expect(screen.queryByTestId("media-viewer-bar")).toBeNull();
    action("activate");
    expect(bar()).toBeTruthy();
  });

  it("tries a failed picture again instead of hiding the bars", async () => {
    const { resolve } = await viewer(0, { items: [picture("one")] });
    // A single picture: no thumbnails and no position.
    expect(screen.queryByTestId("image-preview-thumbnails")).toBeNull();
    expect(stage()).not.toHaveProp("accessibilityValue");
    // The picture cannot display twice: it is unavailable.
    const image = () => waitFor(() => screen.UNSAFE_getByType(Image));
    fireEvent(await image(), "error");
    fireEvent(await image(), "error");
    expect(await screen.findByText("Image unavailable")).toBeTruthy();
    const calls = jest.mocked(resolve).mock.calls.length;
    action("activate");
    expect(bar()).toBeTruthy();
    await waitFor(() => {
      expect(jest.mocked(resolve).mock.calls.length).toBeGreaterThan(calls);
    });
  });

  it("closes once from Back or the system's back", async () => {
    const { onClose } = await viewer(0);
    fireEvent(screen.UNSAFE_getByType(Modal), "requestClose");
    expect(onClose).toHaveBeenCalledTimes(1);
    fireEvent.press(within(bar()).getByRole("button", { name: "Back" }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("shares only a loaded workspace picture", async () => {
    await viewer(0, { resolve: () => new Promise(() => undefined) });
    expect(within(bar()).getByRole("button", { name: "Share" })).toBeDisabled();
  });

  it("names an unlabeled picture and shows nothing for an empty gallery", async () => {
    await viewer(0, {
      items: [{ kind: "image", path: "/workspace/x.png", label: "" }],
    });
    expect(title("Image")).toBeTruthy();
    expect(stage()).toHaveProp("accessibilityLabel", "Image");
  });

  it("renders nothing without pictures", async () => {
    await viewer(0, { items: [] });
    expect(screen.queryByTestId("image-preview")).toBeNull();
  });
});
