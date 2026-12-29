import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react-native";
import { buildClient } from "@opencuria/client/client.fixtures";
import { isRecord } from "@opencuria/chat-core/records";
import { Alert } from "react-native";
import { State } from "react-native-gesture-handler";
import {
  fireGestureHandler,
  getByGestureTestId,
} from "react-native-gesture-handler/jest-utils";
import * as Clipboard from "expo-clipboard";
import * as Sharing from "expo-sharing";
import { ThemeProvider } from "../../ui/theme";
import type { ToolDetailSheetProps } from "../ToolDetailSheet";
import { FileViewerSheet } from "./FileViewerSheet";
import { FilesPanel } from "./FilesPanel";
import { hasNativePdfView } from "./PdfPreview";
import {
  activeRecording,
  setRecordingMode,
  startRecording,
} from "../../voice/voiceRecording";
import { actAsync, prop } from "../../ui/testing.fixtures";
import { nth, present } from "../../platform/expectations.fixtures";

jest.mock("../../voice/voiceRecorder", () => ({
  VOICE_MIME_TYPE: "audio/mp4",
  requestMicrophone: jest.fn(() => Promise.resolve("granted")),
  startVoiceCapture: jest.fn(() =>
    Promise.resolve({
      sample: () => ({ durationMs: 1200, decibels: -30, recording: true }),
      stop: () =>
        Promise.resolve({ uri: "file:///cache/rec.m4a", durationMs: 4200 }),
      cancel: () => Promise.resolve(undefined),
      onInterrupted: () => () => undefined,
    }),
  ),
}));
jest.mock("../../platform/haptics", () => ({ lightTapHaptic: jest.fn() }));
jest.mock("expo-crypto", () => ({
  randomUUID: () => "6a1d0f6e-6f8a-4c5e-9a0b-3d2f1e4c5b6a",
}));

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

jest.mock(
  "remend",
  () => ({ __esModule: true, default: (markdown: string) => markdown }),
  { virtual: true },
);

jest.mock("expo-clipboard", () => ({ setStringAsync: jest.fn() }));
jest.mock("expo-sharing", () => ({
  isAvailableAsync: jest.fn().mockResolvedValue(true),
  shareAsync: jest.fn().mockResolvedValue(undefined),
}));
// Test boundary for the PDFKit / PdfRenderer view.
jest.mock("./PdfPreview", () => {
  const { Pressable } =
    require("react-native") as typeof import("react-native");
  return {
    hasNativePdfView: jest.fn(() => true),
    PdfPreview: ({
      uri,
      name,
      onError,
    }: {
      uri: string;
      name: string;
      onError: (message: string) => void;
    }) => (
      <Pressable
        testID="file-pdf"
        accessibilityLabel={`${name} ${uri}`}
        onPress={() => {
          onError("This PDF is password-protected.");
        }}
      />
    ),
  };
});
jest.mock("../ToolDetailSheet", () => {
  const { View, Text, Pressable } =
    require("react-native") as typeof import("react-native");
  return {
    ToolDetailSheet: ({
      children,
      title,
      actions,
      onAction,
      onClose,
      testID,
    }: ToolDetailSheetProps) => (
      <View testID={testID}>
        <Text>{title}</Text>
        <Pressable
          accessibilityRole="button"
          accessibilityLabel="Close"
          onPress={onClose}
        />
        {actions?.map((action) => (
          <Pressable
            key={action.id}
            accessibilityRole="button"
            accessibilityLabel={action.title}
            onPress={() => onAction?.(action.id)}
          />
        ))}
        {children}
      </View>
    ),
  };
});

/** What `client.files.readBytes` returns for a small file. */
function textBytes(text: string) {
  const bytes = new TextEncoder().encode(text);
  return { link: { size: bytes.length }, bytes, truncated: false };
}

function setup(file: string | null = "/workspace/index.ts", connected = true) {
  const readBytes = jest
    .fn()
    .mockResolvedValue(textBytes("const answer = 42;"));
  const client = { files: { readBytes } };
  const release = jest.fn();
  const media = {
    describe: jest.fn().mockResolvedValue({ size: 1024, thumbnailUrl: "" }),
    resolvePinned: jest
      .fn()
      .mockResolvedValue({ uri: "file:///cached-media", release }),
    openFile: jest.fn().mockResolvedValue({
      uri: "file:///download",
      mimeType: "application/pdf",
    }),
    saveAttachment: jest.fn().mockResolvedValue("file:///attachment"),
    shareAttachment: jest.fn().mockResolvedValue(undefined),
  };
  const onInsertIntoChat = jest.fn();
  const onClose = jest.fn();
  const element = (target: string | null) => (
    <ThemeProvider>
      <FileViewerSheet
        client={client}
        workspaceId="ws"
        media={connected ? media : null}
        file={target}
        bottomInset={0}
        onClose={onClose}
        onInsertIntoChat={onInsertIntoChat}
      />
    </ThemeProvider>
  );
  const tree = render(element(file));
  return {
    ...tree,
    element,
    readBytes,
    media,
    release,
    onInsertIntoChat,
    onClose,
  };
}

beforeEach(() => {
  jest.clearAllMocks();
  jest.mocked(hasNativePdfView).mockReturnValue(true);
});

it("opens an explorer file in the same viewer and returns to the file tree", async () => {
  const readBytes = jest
    .fn()
    .mockResolvedValue(textBytes("const answer = 42;"));
  const client = buildClient({
    files: {
      listFiles: jest.fn().mockResolvedValue({
        entries: [{ path: "/workspace/index.ts", type: "file" }],
      }),
      readBytes,
    },
  });
  render(
    <ThemeProvider>
      <FilesPanel
        client={client}
        workspaceId="ws"
        workspaceName="demo"
        active
        media={null}
        bottomInset={0}
      />
    </ThemeProvider>,
  );
  fireEvent.press(await screen.findByRole("button", { name: "index.ts" }));
  await screen.findByTestId("file-source");
  expect(readBytes).toHaveBeenCalledWith("ws", "/workspace/index.ts", {
    maxBytes: 1024 * 1024,
  });
  fireEvent.press(screen.getByRole("button", { name: "Close" }));
  expect(screen.queryByTestId("file-viewer")).toBeNull();
  expect(screen.getByRole("button", { name: "index.ts" })).toBeTruthy();
});

it("shows TypeScript source and offers the explorer's copy and mention actions", async () => {
  const { readBytes, media, onInsertIntoChat, onClose } = setup();
  await screen.findByTestId("file-source");
  expect(readBytes).toHaveBeenCalledWith("ws", "/workspace/index.ts", {
    maxBytes: 1024 * 1024,
  });
  expect(media.resolvePinned).not.toHaveBeenCalled();
  fireEvent.press(screen.getByRole("button", { name: "Copy contents" }));
  expect(Clipboard.setStringAsync).toHaveBeenCalledWith("const answer = 42;");
  fireEvent.press(screen.getByRole("button", { name: "Mention in chat" }));
  expect(onInsertIntoChat).toHaveBeenCalledWith("@file:/workspace/index.ts ");
  fireEvent.press(screen.getByRole("button", { name: "Close" }));
  expect(onClose).toHaveBeenCalled();
});

it.each(["photo.png", "clip.mp4"])(
  "pins %s until the viewer closes",
  async (name) => {
    const { media, release, unmount } = setup(`/workspace/${name}`);
    if (name.endsWith("mp4")) await screen.findByTestId("file-video");
    else await screen.findByLabelText(name);
    expect(media.resolvePinned).toHaveBeenCalledWith(`/workspace/${name}`);
    expect(release).not.toHaveBeenCalled();
    unmount();
    expect(release).toHaveBeenCalledTimes(1);
  },
);

it("releases a media request that finishes after closing", async () => {
  const { rerender, element, media, release } = setup(null);
  let resolve!: (value: { uri: string; release: () => void }) => void;
  media.resolvePinned.mockReturnValueOnce(
    new Promise((done) => {
      resolve = done;
    }),
  );
  rerender(element("/workspace/late.png"));
  rerender(element(null));
  await actAsync(() => {
    resolve({ uri: "file:///late", release });
  });
  expect(release).toHaveBeenCalledTimes(1);
  expect(screen.queryByTestId("file-viewer")).toBeNull();
});

it("shows permission errors in the viewer and can retry", async () => {
  const { rerender, element, readBytes } = setup(null);
  readBytes.mockRejectedValueOnce(new Error("Permission denied"));
  rerender(element("/workspace/private.txt"));
  await screen.findByText("Permission denied");
  expect(screen.queryByTestId("file-source")).toBeNull();
  fireEvent.press(screen.getByRole("button", { name: "Try again" }));
  await screen.findByTestId("file-source");
});

it("offers sharing for binary files without displaying them as text", async () => {
  const { rerender, element, readBytes, media } = setup(null);
  readBytes.mockResolvedValueOnce(textBytes("PK\0"));
  media.openFile.mockResolvedValueOnce({
    uri: "file:///download",
    mimeType: "application/zip",
  });
  rerender(element("/workspace/archive.zip"));
  await screen.findByText("This file can't be shown as text.");
  expect(screen.queryByRole("button", { name: "Word wrap" })).toBeNull();
  // One Share button in the body, one action in the header.
  fireEvent.press(nth(screen.getAllByRole("button", { name: "Share" }), 0));
  await waitFor(() => {
    expect(Sharing.shareAsync).toHaveBeenCalledWith("file:///download", {
      mimeType: "application/zip",
      dialogTitle: "archive.zip",
    });
  });
  expect(media.openFile).toHaveBeenCalledWith("/workspace/archive.zip");
});

it("shows workspace PDFs in the native document view and shares the same file", async () => {
  const { readBytes, media } = setup("/workspace/docs/report.pdf");
  await screen.findByLabelText("report.pdf file:///download");
  expect(media.openFile).toHaveBeenCalledWith("/workspace/docs/report.pdf");
  expect(readBytes).not.toHaveBeenCalled();
  expect(screen.queryByRole("button", { name: "Word wrap" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Copy contents" })).toBeNull();
  fireEvent.press(screen.getByRole("button", { name: "Share" }));
  await waitFor(() => {
    expect(Sharing.shareAsync).toHaveBeenCalledWith("file:///download", {
      mimeType: "application/pdf",
      dialogTitle: "report.pdf",
    });
  });
  expect(media.openFile).toHaveBeenCalledTimes(1);
});

it("asks to try again when sharing fails without a reason", async () => {
  const alert = jest.spyOn(Alert, "alert").mockImplementation(() => undefined);
  setup("/workspace/docs/report.pdf");
  await screen.findByLabelText("report.pdf file:///download");
  jest.mocked(Sharing.shareAsync).mockRejectedValueOnce(new Error(""));
  fireEvent.press(screen.getByRole("button", { name: "Share" }));
  await waitFor(() => {
    expect(alert).toHaveBeenCalledWith("Can't share file", "Please try again.");
  });
  alert.mockRestore();
});

it("reports PDF download failures with a retry", async () => {
  const { rerender, element, media } = setup(null);
  media.openFile.mockRejectedValueOnce(new Error("Workspace is offline"));
  rerender(element("/workspace/report.pdf"));
  await screen.findByText("Workspace is offline");
  fireEvent.press(screen.getByRole("button", { name: "Try again" }));
  await screen.findByTestId("file-pdf");
});

describe("a file with a rendered preview", () => {
  /** The viewer on a file that holds this text. */
  function show(path: string, text: string, truncated = false) {
    const shown = setup(null);
    shown.readBytes.mockResolvedValueOnce({ ...textBytes(text), truncated });
    shown.rerender(shown.element(path));
    return shown;
  }

  it("switches Markdown between preview and source and copies its path", async () => {
    show("/workspace/docs/notes.md", "# Release notes");
    await screen.findByText("# Release notes");
    expect(screen.queryByTestId("file-source")).toBeNull();
    expect(screen.queryByRole("button", { name: "Word wrap" })).toBeNull();
    fireEvent.press(screen.getByRole("button", { name: "Source" }));
    expect(screen.getByTestId("file-source")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Word wrap" })).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "Preview" }));
    expect(screen.queryByTestId("file-source")).toBeNull();
    fireEvent.press(screen.getByRole("button", { name: "Copy path" }));
    expect(Clipboard.setStringAsync).toHaveBeenCalledWith(
      "/workspace/docs/notes.md",
    );
  });

  it("shows a table with a cell for every column and says when it is cut off", async () => {
    show("/workspace/people.csv", "name,city\nAda,London\nGrace", true);
    await screen.findByText("London");
    expect(screen.getByText("Grace")).toBeTruthy();
    expect(screen.getAllByText("")).toHaveLength(1);
    expect(screen.getByText("Preview limited to the first 1 MB.")).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "Source" }));
    expect(screen.getByTestId("file-source")).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "Table" }));
    expect(screen.getByText("London")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Copy preview" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Copy contents" })).toBeNull();
  });

  it("draws an SVG and keeps its source one tap away", async () => {
    const svg = '<svg viewBox="0 0 1 1"><rect width="1" height="1" /></svg>';
    show("/workspace/logo.svg", svg);
    await screen.findByRole("button", { name: "Copy contents" });
    expect(screen.queryByTestId("file-source")).toBeNull();
    fireEvent.press(screen.getByRole("button", { name: "Source" }));
    expect(screen.getByTestId("file-source")).toBeTruthy();
  });
});

it("keeps word wrap for the next file of this app session", async () => {
  const { unmount } = setup("/workspace/one.txt");
  /** How many lines of the screen a line of the file may take. */
  const height = async () => {
    let line = await screen.findByText("const answer = 42;");
    while (prop(line, "selectable") !== true)
      line = present(line.parent, "the line around its tokens");
    return prop(line, "numberOfLines");
  };
  expect(await height()).toBe(1);
  fireEvent.press(screen.getByRole("button", { name: "Word wrap" }));
  expect(await height()).toBeUndefined();
  unmount();
  setup("/workspace/two.txt");
  expect(await height()).toBeUndefined();
  fireEvent.press(screen.getByRole("button", { name: "Word wrap" }));
  expect(await height()).toBe(1);
});

it("says what media and documents need without a connected workspace", () => {
  const { rerender, element } = setup("/workspace/photo.png", false);
  expect(screen.getByText("Media need a connected workspace.")).toBeTruthy();
  rerender(element("/workspace/report.pdf"));
  expect(
    screen.getByText("Documents need a connected workspace."),
  ).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Share" })).toBeNull();
  expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy();
});

it("opens no share sheet on a device that has none", async () => {
  const { media } = setup("/workspace/notes.txt");
  await screen.findByTestId("file-source");
  jest.mocked(Sharing.isAvailableAsync).mockResolvedValueOnce(false);
  fireEvent.press(screen.getByRole("button", { name: "Share" }));
  await waitFor(() => {
    expect(Sharing.isAvailableAsync).toHaveBeenCalled();
  });
  expect(media.openFile).toHaveBeenCalledWith("/workspace/notes.txt");
  expect(Sharing.shareAsync).not.toHaveBeenCalled();
});

/** FlatList's viewability callback, as the test calls it. */
function isViewabilityReporter(
  value: unknown,
): value is (info: {
  viewableItems: { index: number }[];
  changed: unknown[];
}) => void {
  return typeof value === "function";
}

/** The recording's visual timeline, from the call that adopted it. */
function timelineOf(call: readonly unknown[]): {
  views: unknown[];
  pointers: Record<string, unknown>[];
} {
  const parsed: unknown = JSON.parse(String(call[1]));
  if (!isRecord(parsed)) throw new Error("Expected a recording timeline.");
  const { views, pointers } = parsed;
  if (!Array.isArray(views) || !Array.isArray(pointers))
    throw new Error("Expected views and pointers.");
  return { views, pointers: pointers.filter(isRecord) };
}

describe("while a recording runs", () => {
  const SOURCE = [
    "import x from 'y';",
    "",
    "const answer = 42;",
    "export default answer;",
  ];

  async function recording() {
    const files = {
      files: {
        adopt: jest.fn(() => Promise.resolve(3000)),
        adoptVisual: jest.fn(() => Promise.resolve()),
        remove: jest.fn(() => Promise.resolve()),
      },
      queue: { add: jest.fn(() => Promise.resolve()) },
    };
    await act(async () => {
      await startRecording({
        owner: Symbol("test"),
        scope: { workspaceId: "ws" },
        shared: files,
        client: null,
        notify: jest.fn(),
      });
    });
    return files;
  }

  afterEach(() => activeRecording()?.cancel());

  /** The viewer on a file with these lines. */
  async function sourceFile(path: string, lines: string[]) {
    const readBytes = jest.fn().mockResolvedValue(textBytes(lines.join("\n")));
    render(
      <ThemeProvider>
        <FileViewerSheet
          client={{ files: { readBytes } }}
          workspaceId="ws"
          media={null}
          file={path}
          bottomInset={0}
          onClose={jest.fn()}
        />
      </ThemeProvider>,
    );
    return path.endsWith(".md") ? null : screen.findByTestId("file-source");
  }

  it("keeps the lines on screen and the line under a finger, in Use and Point mode", async () => {
    const files = await recording();
    const list = present(
      await sourceFile("/workspace/src/answer.ts", SOURCE),
      "the source list",
    );
    expect(present(activeRecording(), "a recording").state.surface).toEqual({
      kind: "file",
      pointable: true,
    });
    const reportViewable = prop(list, "onViewableItemsChanged");
    if (!isViewabilityReporter(reportViewable))
      throw new Error("The source list reports no viewable lines.");
    act(() => {
      reportViewable({
        viewableItems: [{ index: 1 }, { index: 2 }],
        changed: [],
      });
    });
    // Use: a tap marks the line under it (rows are 19 points, 8 above).
    await actAsync(() => {
      fireGestureHandler(getByGestureTestId("file-source-tap"), [
        { state: State.BEGAN, x: 40, y: 50 },
        { state: State.ACTIVE, x: 40, y: 50 },
        { state: State.END, x: 40, y: 50 },
      ]);
    });
    // Point: the laser shows lines without scrolling.
    act(() => {
      setRecordingMode("point");
    });
    await screen.findByTestId("file-source-pointer");
    await actAsync(() => {
      fireGestureHandler(getByGestureTestId("file-source-pointer"), [
        { state: State.BEGAN, x: 40, y: 65 },
        { state: State.ACTIVE, x: 40, y: 70 },
        { state: State.END, x: 40, y: 70 },
      ]);
    });
    await act(() => present(activeRecording(), "a recording").finish());
    const timeline = timelineOf(nth(files.files.adoptVisual.mock.calls, 0));
    const target = {
      kind: "file",
      path: "/workspace/src/answer.ts",
      width: 22,
      height: 4,
    };
    expect(timeline.views).toEqual([
      expect.objectContaining({ target, region: [0, 1, 22, 2] }),
    ]);
    const downs = timeline.pointers.filter(
      (pointer) => pointer["event"] === "down",
    );
    expect(downs).toEqual([
      expect.objectContaining({
        y: 2,
        mode: "use",
        target,
        element: { role: "line", text: "const answer = 42;" },
      }),
      expect.objectContaining({
        y: 3,
        mode: "point",
        target,
        element: { role: "line", text: "export default answer;" },
      }),
    ]);
  });
});
