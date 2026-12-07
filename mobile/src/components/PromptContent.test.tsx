import React from "react";
import { Linking } from "react-native";
import { act, fireEvent, render, screen } from "@testing-library/react-native";
import type {
  ComposerFileToken,
  ComposerToken,
} from "@opencuria/chat-core/composerTokens";
import { ThemeProvider, getTheme } from "../ui/theme";
import type { MarkdownMedia } from "./markdownMedia";
import type { MediaGallery } from "./chatGallery";
import { MediaGalleryContext } from "./MediaViewer";
import { PromptImages, PromptParagraph } from "./PromptContent";
import type { PromptRun } from "./promptBlocks";
import type {
  ChatMediaResolver,
  WorkspaceMediaState,
} from "./useWorkspaceMedia";

type Fixtures = typeof import("../ui/testing.fixtures");

jest.mock("lucide-react-native", () =>
  jest.requireActual<Fixtures>("../ui/testing.fixtures").lucideIconsHidden(),
);
jest.mock("expo-image", () =>
  jest.requireActual<Fixtures>("../ui/testing.fixtures").expoImage(),
);
// Media states come from the hook; PromptImages decides what each shows.
interface MediaDouble {
  media: Record<string, WorkspaceMediaState>;
  retry: jest.Mock;
  request: jest.Mock;
  reportDisplayError: jest.Mock;
  calls: unknown[];
}
const mockMedia: MediaDouble = {
  media: {},
  retry: jest.fn(),
  request: jest.fn(),
  reportDisplayError: jest.fn(),
  calls: [],
};
jest.mock("./useWorkspaceMedia", () => ({
  ...jest.requireActual<typeof import("./useWorkspaceMedia")>(
    "./useWorkspaceMedia",
  ),
  useWorkspaceMedia: (options: unknown) => {
    mockMedia.calls.push(options);
    return mockMedia;
  },
}));
const mockViewers: { gallery: MediaGallery; onClose: () => void }[] = [];
jest.mock("./MediaViewer", () => ({
  ...jest.requireActual<typeof import("./MediaViewer")>("./MediaViewer"),
  MediaViewer: (props: { gallery: MediaGallery; onClose: () => void }) => {
    mockViewers.push(props);
    const { View: MockView } =
      jest.requireActual<typeof import("react-native")>("react-native");
    return <MockView testID="viewer" />;
  },
}));

const light = getTheme("light");
const file = (path: string): ComposerToken => ({
  kind: "file",
  raw: `@file:${path}`,
  path,
  name: path.split("/").pop() ?? path,
  start: 0,
  end: 0,
});

function paragraph(runs: PromptRun[], onOpenFile?: (path: string) => void) {
  render(
    <ThemeProvider initialMode="light">
      <PromptParagraph runs={runs} onOpenFile={onOpenFile} testID="paragraph" />
    </ThemeProvider>,
  );
}

describe("PromptParagraph", () => {
  it("styles its runs: strong, emphasis, code, struck links", () => {
    paragraph([
      { kind: "text", text: "bold", strong: true },
      { kind: "text", text: "italic", em: true },
      { kind: "text", text: "code", code: true },
      { kind: "text", text: "gone", strike: true },
      { kind: "text", text: "old link", strike: true, href: "https://a.dev" },
      { kind: "text", text: "link", href: "https://a.dev" },
    ]);
    expect(screen.getByText("bold")).toHaveStyle({ fontWeight: "600" });
    expect(screen.getByText("italic")).toHaveStyle({ fontStyle: "italic" });
    expect(screen.getByText("code")).toHaveStyle({
      fontFamily: "monospace",
      backgroundColor: light.codeBackground,
    });
    expect(screen.getByText("gone")).toHaveStyle({
      textDecorationLine: "line-through",
    });
    expect(screen.getByText("old link")).toHaveStyle({
      textDecorationLine: "underline line-through",
    });
    expect(screen.getByText("link")).toHaveStyle({
      textDecorationLine: "underline",
    });
    expect(screen.getByText("bold")).not.toHaveProp("onPress");
  });

  it("opens workspace links in the file viewer and safe web links outside", () => {
    const openURL = jest.spyOn(Linking, "openURL").mockResolvedValue(true);
    try {
      const onOpenFile = jest.fn();
      paragraph(
        [
          { kind: "text", text: "notes", href: "docs/notes.md#intro" },
          { kind: "text", text: "site", href: "https://example.com/docs" },
          {
            kind: "text",
            text: "leak",
            href: "https://example.com/?token=secret",
          },
        ],
        onOpenFile,
      );
      fireEvent.press(screen.getByText("notes"));
      // Relative to the workspace, without the fragment.
      expect(onOpenFile).toHaveBeenCalledWith("/workspace/docs/notes.md");
      fireEvent.press(screen.getByText("site"));
      expect(openURL).toHaveBeenCalledWith("https://example.com/docs");
      fireEvent.press(screen.getByText("leak"));
      expect(openURL).toHaveBeenCalledTimes(1);
    } finally {
      openURL.mockRestore();
    }
  });

  it("draws file mentions as chips that open the file", () => {
    const onOpenFile = jest.fn();
    paragraph(
      [
        { kind: "text", text: "See " },
        { kind: "mention", token: file("/workspace/src/very-long-name.ts") },
      ],
      onOpenFile,
    );
    fireEvent.press(
      screen.getByRole("button", { name: "Open file src/very-long-name.ts" }),
    );
    expect(onOpenFile).toHaveBeenCalledWith("/workspace/src/very-long-name.ts");
  });

  it("shows a file chip without a viewer and an agent chip in the ink", () => {
    paragraph([
      { kind: "mention", token: file("/workspace/a.ts") },
      {
        kind: "mention",
        token: {
          kind: "agent",
          raw: "@agent:explore",
          name: "explore",
          start: 0,
          end: 0,
        },
      },
    ]);
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.getByLabelText("a.ts")).toBeTruthy();
    expect(screen.getByLabelText("Agent explore")).toBeTruthy();
    expect(screen.getByText("@agent:explore")).toHaveStyle({
      color: light.primary,
    });
  });
});

describe("PromptImages", () => {
  const images = [file("/workspace/a.png"), file("/workspace/b.png")].filter(
    (token): token is ComposerFileToken => token.kind === "file",
  );
  const resolve: ChatMediaResolver = jest.fn(() =>
    Promise.resolve("file:///x"),
  );

  function show(
    states: Record<string, WorkspaceMediaState>,
    props: Partial<React.ComponentProps<typeof PromptImages>> = {},
    openGallery?: (
      item: MarkdownMedia,
      items: readonly MarkdownMedia[],
    ) => void,
  ) {
    mockMedia.media = states;
    const tree = (
      <ThemeProvider>
        <PromptImages images={images} resolveMedia={resolve} {...props} />
      </ThemeProvider>
    );
    render(
      openGallery ? (
        <MediaGalleryContext.Provider value={openGallery}>
          {tree}
        </MediaGalleryContext.Provider>
      ) : (
        tree
      ),
    );
  }

  beforeEach(() => {
    mockMedia.calls.length = 0;
    mockViewers.length = 0;
    jest.clearAllMocks();
  });

  it("loads the prompt's pictures in the chat's scope", () => {
    show({}, { mediaScopeKey: 7, mediaVisible: false });
    expect(mockMedia.calls.at(-1)).toEqual({
      paths: ["/workspace/a.png", "/workspace/b.png"],
      resolve,
      scope: "7",
      active: false,
    });
  });

  it("opens a shown picture in the chat's gallery", () => {
    const openGallery = jest.fn<
      undefined,
      [MarkdownMedia, readonly MarkdownMedia[]]
    >();
    show(
      { "/workspace/a.png": { status: "ready", uri: "file:///a.png" } },
      {},
      openGallery,
    );
    fireEvent.press(
      screen.getByRole("button", { name: "Open image preview a.png" }),
    );
    const [item, items] = openGallery.mock.calls[0] ?? [];
    expect(item).toEqual({
      kind: "image",
      path: "/workspace/a.png",
      label: "a.png",
    });
    expect(items).toHaveLength(2);
    expect(mockViewers).toHaveLength(0);
  });

  it("opens its own viewer outside a chat and closes it", () => {
    show({ "/workspace/a.png": { status: "ready", uri: "file:///a.png" } });
    fireEvent.press(
      screen.getByRole("button", { name: "Open image preview a.png" }),
    );
    const viewer = mockViewers.at(-1);
    expect(viewer?.gallery.items).toHaveLength(2);
    act(() => {
      viewer?.onClose();
    });
    expect(screen.queryByTestId("viewer")).toBeNull();
  });

  it("reports a picture that cannot display", () => {
    show({ "/workspace/a.png": { status: "ready", uri: "file:///a.png" } });
    fireEvent(screen.getByLabelText("a.png"), "error");
    expect(mockMedia.reportDisplayError).toHaveBeenCalledWith(
      "/workspace/a.png",
    );
  });

  it("retries a failed picture and loads a waiting one on a tap", () => {
    show({
      "/workspace/a.png": { status: "failed" },
      "/workspace/b.png": {
        status: "tap",
        preview: { size: 4_000_000, thumbnailUrl: "" },
      },
    });
    fireEvent.press(
      screen.getByRole("button", { name: "Retry loading a.png" }),
    );
    expect(mockMedia.retry).toHaveBeenCalledWith("/workspace/a.png");
    fireEvent.press(
      screen.getByRole("button", { name: "Load image b.png, 3.8 MB" }),
    );
    expect(mockMedia.request).toHaveBeenCalledWith("/workspace/b.png");
  });

  it("spins while a resolver loads and names the picture without one", () => {
    show({});
    expect(screen.getAllByLabelText(/^Loading /)).toHaveLength(2);
    expect(screen.queryByText("a.png")).toBeNull();
  });

  it("names the pictures it cannot load at all", () => {
    show({}, { resolveMedia: undefined });
    expect(screen.getByText("a.png")).toBeTruthy();
    expect(screen.getByText("b.png")).toBeTruthy();
  });
});
