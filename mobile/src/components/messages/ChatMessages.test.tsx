import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react-native";
import * as Sharing from "expo-sharing";
import { State } from "react-native-gesture-handler";
import {
  fireGestureHandler,
  getByGestureTestId,
} from "react-native-gesture-handler/jest-utils";
import { ChatMessages } from "./ChatMessages";
import { Animated, Text } from "react-native";
import { ThemeProvider } from "../../ui/theme";
import type { HarnessMessage, HarnessPart } from "@opencuria/chat-core/harness";
import { buildHarnessSession } from "@opencuria/chat-core/harness.fixtures";
import { actAsync, prop } from "../../ui/testing.fixtures";

type Fixtures = typeof import("../../ui/testing.fixtures");

jest.mock("lucide-react-native", () =>
  jest.requireActual<Fixtures>("../../ui/testing.fixtures").lucideIconViews(),
);
jest.mock("@legendapp/list/keyboard", () =>
  jest
    .requireActual<Fixtures>("../../ui/testing.fixtures")
    .keyboardLegendList(() => ({
      scrollToEnd: mockScrollToEnd,
      nearEnd: mockNearEnd,
      nearEndListeners: mockNearEndListeners,
    })),
);
const mockScrollToEnd = jest.fn().mockResolvedValue(undefined);
const mockNearEnd = { current: true };
const mockNearEndListeners = new Set<(nearEnd: boolean) => void>();
jest.mock("react-native-enriched-markdown", () =>
  jest
    .requireActual<Fixtures>("../../ui/testing.fixtures")
    .enrichedMarkdownText(),
);
jest.mock("expo-image", () =>
  jest.requireActual<Fixtures>("../../ui/testing.fixtures").expoImage(),
);
jest.mock(
  "remend",
  () =>
    jest.requireActual<Fixtures>("../../ui/testing.fixtures").remendUnchanged(),
  { virtual: true },
);
jest.mock("react-native-safe-area-context", () =>
  jest.requireActual<Fixtures>("../../ui/testing.fixtures").noSafeAreaInsets(),
);

jest.mock("expo-sharing", () => ({
  isAvailableAsync: jest.fn().mockResolvedValue(true),
  shareAsync: jest.fn().mockResolvedValue(undefined),
}));

const message = (parts: HarnessPart[]): HarnessMessage => ({
  id: "m1",
  session_id: "s1",
  role: "assistant",
  content: "",
  parts,
});
const part = (
  id: string,
  type: HarnessPart["type"],
  output: string,
  position: number,
): HarnessPart => ({
  id,
  session_id: "s1",
  type,
  title: "",
  state: "completed",
  output,
  position,
});

beforeEach(() => {
  // Native animations cannot attach to React test renderer's host instances.
  jest.spyOn(Animated, "spring").mockReturnValue({
    start: jest.fn(),
    stop: jest.fn(),
    reset: jest.fn(),
  });
  mockScrollToEnd.mockClear();
  mockNearEnd.current = true;
  mockNearEndListeners.clear();
});

describe("ChatMessages", () => {
  it("shows loading, empty and loaded content without status badges", () => {
    const view = render(
      <ThemeProvider>
        <ChatMessages
          loading
          messages={[message([part("stale", "text", "Previous chat", 0)])]}
          onPullUpAtEnd={jest.fn()}
        />
      </ThemeProvider>,
    );
    expect(screen.getByTestId("chat-loading")).toBeTruthy();
    expect(screen.queryByText("Previous chat")).toBeNull();
    expect(screen.queryByText("What can I help with?")).toBeNull();
    view.rerender(
      <ThemeProvider>
        <ChatMessages messages={[]} />
      </ThemeProvider>,
    );
    expect(screen.queryByTestId("chat-loading")).toBeNull();
    expect(screen.getByText("What can I help with?")).toBeTruthy();
    view.rerender(
      <ThemeProvider>
        <ChatMessages
          messages={[message([part("reply", "text", "Answer", 0)])]}
          sessions={[
            buildHarnessSession({
              id: "s1",
              workspace_id: "w1",
              title: "Chat",
              model: "m",
              status: "busy",
            }),
          ]}
        />
      </ThemeProvider>,
    );
    expect(screen.getByText("Answer")).toBeTruthy();
    expect(screen.queryByText(/is working/)).toBeNull();
    expect(screen.queryByTestId("chat-loading")).toBeNull();
  });

  it("names a prompt's skills from the host's list", () => {
    render(
      <ThemeProvider>
        <ChatMessages
          messages={[
            {
              id: "u1",
              session_id: "s1",
              role: "user",
              content: "Check it",
              skill_ids: ["sk1"],
              parts: [],
            },
          ]}
          skills={[{ id: "sk1", name: "Review" }]}
        />
      </ThemeProvider>,
    );
    expect(screen.getByTestId("chat-message-skills-u1")).toHaveTextContent(
      "Review",
    );
  });

  it("folds finished work with its elapsed time and leaves the final answer visible", () => {
    const transcript = {
      ...message([
        part("intro", "text", "Checking the renderer", 0),
        { ...part("read", "tool", "", 1), tool: "read" },
        part("answer", "text", "Fixed the layout", 2),
      ]),
      created_at: "2026-10-30T10:00:00Z",
    };
    const view = render(
      <ThemeProvider>
        <ChatMessages busy messages={[transcript]} />
      </ThemeProvider>,
    );
    expect(screen.queryByTestId("chat-worked-for")).toBeNull();
    expect(screen.getByText("Checking the renderer")).toBeTruthy();
    expect(
      screen.getByRole("button", { name: "Explored 1 file" }),
    ).toBeTruthy();
    view.rerender(
      <ThemeProvider>
        <ChatMessages
          messages={[
            {
              ...transcript,
              completed_at: "2026-10-30T10:05:11Z",
            },
          ]}
        />
      </ThemeProvider>,
    );
    const disclosure = screen.getByRole("button", {
      name: "Worked for 5m 11s",
    });
    expect(disclosure).toBeCollapsed();
    expect(screen.queryByText("Checking the renderer")).toBeNull();
    expect(screen.getByText("Fixed the layout")).toBeTruthy();
    fireEvent.press(disclosure);
    expect(disclosure).toBeExpanded();
    expect(screen.getByText("Checking the renderer")).toBeTruthy();
    const activity = screen.getByRole("button", { name: "Explored 1 file" });
    expect(prop(disclosure, "style")).toEqual(prop(activity, "style"));
    fireEvent.press(disclosure);
    expect(screen.queryByText("Checking the renderer")).toBeNull();
    expect(screen.getByText("Fixed the layout")).toBeTruthy();
  });

  it("keeps a live reply without a server position after the persisted turns", () => {
    const persisted = (
      id: string,
      role: HarnessMessage["role"],
      position: number,
    ): HarnessMessage => ({
      id,
      session_id: "s1",
      role,
      content: id,
      parts: [],
      position,
      completed_at: "2026-10-27T10:00:00Z",
    });
    const live: HarnessMessage = {
      id: "live",
      session_id: "s1",
      role: "assistant",
      content: "",
      parts: [part("live-text", "text", "Streaming reply", 0)],
      created_at: "2026-10-27T10:05:00Z",
    };
    render(
      <ThemeProvider>
        <ChatMessages
          busy
          messages={[
            persisted("first", "user", 0),
            live,
            persisted("answer", "assistant", 1),
            persisted("follow-up", "user", 2),
          ]}
        />
      </ThemeProvider>,
    );
    const order = screen
      .getAllByTestId(/^chat-message-(first|answer|follow-up|live)$/)
      .map((row) => prop(row, "testID"));
    expect(order).toEqual([
      "chat-message-first",
      "chat-message-answer",
      "chat-message-follow-up",
      "chat-message-live",
    ]);
  });

  it("ends the transcript with the prompt being edited and notes the restart", async () => {
    const onEdit = jest.fn();
    const row = (
      id: string,
      role: HarnessMessage["role"],
      position: number,
    ): HarnessMessage => ({
      id,
      session_id: "s1",
      role,
      content: id,
      parts: [],
      position,
      completed_at: "2026-10-27T10:00:00Z",
    });
    const rows = [
      row("first", "user", 0),
      row("first-answer", "assistant", 1),
      row("edited", "user", 2),
      row("edited-answer", "assistant", 3),
      row("later", "user", 4),
    ];
    const view = render(
      <ThemeProvider>
        <ChatMessages
          messages={rows}
          onEdit={onEdit}
          editingMessageId="edited"
        />
      </ThemeProvider>,
    );
    expect(
      screen
        .getAllByTestId(
          /^chat-message-(first|first-answer|edited|edited-answer|later)$/,
        )
        .map((row) => prop(row, "testID")),
    ).toEqual([
      "chat-message-first",
      "chat-message-first-answer",
      "chat-message-edited",
    ]);
    expect(screen.getByTestId("chat-edit-hint-edited")).toHaveTextContent(
      "Editing this message restarts the chat from here.",
    );
    await waitFor(() => {
      expect(mockScrollToEnd).toHaveBeenCalledWith({ animated: true });
    });
    // Only other prompts can be taken for editing meanwhile.
    fireEvent(screen.getByTestId("chat-message-menu-edited"), "longPress");
    expect(screen.queryByRole("button", { name: "Edit" })).toBeNull();

    view.rerender(
      <ThemeProvider>
        <ChatMessages messages={rows} onEdit={onEdit} />
      </ThemeProvider>,
    );
    expect(screen.getByTestId("chat-message-later")).toBeTruthy();
    expect(screen.queryByTestId("chat-edit-hint-edited")).toBeNull();
  });

  it("renders ordered work details and fetches omitted heavy detail only when expanded", async () => {
    const onRequestPartDetail = jest.fn().mockResolvedValue({
      ...part("tool-1", "tool", "Full output", 0),
      input: { tool: "read" },
      detail_loaded: true,
    });
    const transcript = message([
      part("text-1", "text", "Before", 0),
      {
        ...part("tool-1", "tool", "", 1),
        detail_loaded: false,
        display: { tool: "read", summary: "README.md" },
      },
      part("text-2", "text", "After", 2),
    ]);
    render(
      <ThemeProvider>
        <ChatMessages
          messages={[transcript]}
          onRequestPartDetail={onRequestPartDetail}
        />
      </ThemeProvider>,
    );

    // Finished turns hide the leading response and work until expanded.
    expect(screen.queryByText("Before")).toBeNull();
    expect(screen.getByText("After")).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "Worked" }));
    expect(screen.getByText("Before")).toBeTruthy();
    expect(screen.getByText("After")).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "Explored 1 file" }));
    expect(onRequestPartDetail).not.toHaveBeenCalled();
    fireEvent.press(screen.getByRole("button", { name: "read" }));

    await waitFor(() => {
      expect(onRequestPartDetail).toHaveBeenCalledWith("s1", "tool-1");
    });
    expect(screen.getByText("Full output")).toBeTruthy();
    expect(onRequestPartDetail).toHaveBeenCalledTimes(1);
  });

  it("loads workspace tool media through the shared resolver and file viewer", async () => {
    const image = "/workspace/.opencuria/tool-media/abc.png";
    const pdf = "/workspace/.opencuria/tool-media/def.pdf";
    const onRequestPartDetail = jest.fn().mockResolvedValue({
      ...part("tool-1", "tool", "Image read successfully", 0),
      input: { tool: "read" },
      meta: {
        attachments: [
          { type: "file", mime: "image/png", path: image, filename: "cat.png" },
          {
            type: "file",
            mime: "application/pdf",
            path: pdf,
            filename: "spec.pdf",
          },
        ],
      },
      detail_loaded: true,
    });
    // Large tool pictures wait for a tap like any chat picture.
    const resolveMedia = Object.assign(
      // Never settles.
      jest.fn(() => new Promise<string>(() => undefined)),
      {
        describe: jest.fn().mockResolvedValue({
          size: 6 * 1024 * 1024,
          thumbnailUrl: "",
        }),
      },
    );
    const onOpenFile = jest.fn();
    render(
      <ThemeProvider>
        <ChatMessages
          messages={[
            message([
              {
                ...part("tool-1", "tool", "", 0),
                detail_loaded: false,
                display: { tool: "read", summary: "cat.png" },
              },
              part("text-1", "text", "Done", 1),
            ]),
          ]}
          onRequestPartDetail={onRequestPartDetail}
          resolveMedia={resolveMedia}
          onOpenFile={onOpenFile}
        />
      </ThemeProvider>,
    );

    fireEvent.press(screen.getByRole("button", { name: "Worked" }));
    fireEvent.press(screen.getByRole("button", { name: "Explored 1 file" }));
    fireEvent.press(screen.getByRole("button", { name: "read" }));
    fireEvent.press(
      await screen.findByRole("button", { name: "Load image cat.png, 6.0 MB" }),
    );
    await waitFor(() => {
      expect(resolveMedia).toHaveBeenCalledWith(image);
    });
    fireEvent.press(
      screen.getByRole("button", { name: "Open attachment spec.pdf" }),
    );
    expect(onOpenFile).toHaveBeenCalledWith(pdf);
  });

  it.each(["child", undefined])(
    "uses only the explicit subtask chat link: %s",
    (childId) => {
      const onOpenSubtask = jest.fn();
      render(
        <ThemeProvider>
          <ChatMessages
            messages={[
              message([
                {
                  ...part("subtask", "subtask", "", 0),
                  title: "Find renderer",
                  display: childId ? { child_session_id: childId } : {},
                },
              ]),
            ]}
            sessions={[
              buildHarnessSession({
                id: "child",
                parent_id: "s1",
                title: "Find renderer",
                agent_name: "explore",
                model: "m",
              }),
            ]}
            onOpenSubtask={onOpenSubtask}
          />
        </ThemeProvider>,
      );
      fireEvent.press(screen.getByRole("button", { name: "Worked" }));
      fireEvent.press(screen.getByRole("button", { name: "Delegated 1 task" }));
      const row = screen.getByTestId("chat-subtask-subtask");
      if (childId) {
        fireEvent.press(row);
        expect(onOpenSubtask).toHaveBeenCalledWith(childId);
      } else {
        expect(row).toBeDisabled();
        fireEvent.press(row);
        expect(onOpenSubtask).not.toHaveBeenCalled();
      }
    },
  );

  it("shows the apps a message sent below it, once each, not where the tool ran", () => {
    const publish = (
      id: string,
      position: number,
      app: Record<string, unknown>,
    ): HarnessPart => ({
      ...part(id, "tool", "", position),
      tool: "mcp_opencuria_mcp_app_publish",
      display: { tool: "mcp_opencuria_mcp_app_publish", app },
    });
    const todo = {
      app_id: "app-1",
      version_id: "v-1",
      name: "Todo",
      version: 1,
      version_name: "1.0.0",
    };
    const transcript = message([
      part("bash", "tool", "", 0),
      publish("publish-1", 1, todo),
      part("middle", "text", "Now a notes app.", 2),
      publish("publish-2", 3, {
        app_id: "app-2",
        version_id: "n-1",
        name: "Notes",
        version: 1,
        version_name: "",
      }),
      publish("publish-3", 4, { ...todo, version_id: "v-2", version: 2 }),
      part("answer", "text", "Both are on your phone.", 5),
    ]);
    transcript.completed_at = "2026-10-18T12:00:00Z";
    const renderPublishedApp = jest.fn((app: { name: string }) => (
      <Text>{`Install ${app.name}`}</Text>
    ));

    const { rerender } = render(
      <ThemeProvider>
        <ChatMessages
          messages={[transcript]}
          renderPublishedApp={renderPublishedApp}
        />
      </ThemeProvider>,
    );

    // Below the last text of the message, in the order the apps were sent.
    const texts = screen
      .getAllByText(/Both are on your phone\.|Install Todo|Install Notes/)
      .map((node) => prop(node, "children"));
    expect(texts).toEqual([
      "Both are on your phone.",
      "Install Todo",
      "Install Notes",
    ]);
    expect(screen.getByTestId("chat-app-app-1")).toBeTruthy();
    expect(screen.getByTestId("chat-app-app-2")).toBeTruthy();
    // The newest version of an app sent twice.
    expect(renderPublishedApp).toHaveBeenCalledWith(
      expect.objectContaining({ appId: "app-1", versionId: "v-2" }),
    );
    expect(renderPublishedApp).not.toHaveBeenCalledWith(
      expect.objectContaining({ versionId: "v-1" }),
    );

    rerender(
      <ThemeProvider>
        <ChatMessages messages={[transcript]} />
      </ThemeProvider>,
    );
    expect(screen.getByText("Sent Todo to your phone")).toBeTruthy();
    expect(screen.getByText("Sent Notes to your phone")).toBeTruthy();
  });

  it("asks to take the desktop over in place and opens it through the host", () => {
    const transcript = message([
      part("bash", "tool", "", 0),
      {
        ...part("desktop", "tool", "", 1),
        tool: "desktop",
        state: "running",
        display: { desktop_control: { reason: "Enter the SMS code" } },
      },
    ]);
    const onOpenDesktop = jest.fn();
    render(
      <ThemeProvider>
        <ChatMessages
          messages={[transcript]}
          busy
          streamingMessageId="m1"
          onOpenDesktop={onOpenDesktop}
        />
      </ThemeProvider>,
    );
    // Its own card, not folded into the run of work before it.
    expect(
      screen.getByTestId("chat-desktop-control-desktop"),
    ).toHaveTextContent(/Enter the SMS code/);
    fireEvent.press(screen.getByTestId("desktop-control-open"));
    expect(onOpenDesktop).toHaveBeenCalledTimes(1);
  });

  it("opens a tapped picture full screen in a gallery of the whole chat", async () => {
    const messages: HarnessMessage[] = [
      {
        id: "u1",
        session_id: "s1",
        role: "user",
        content: "Compare with @file:/workspace/mock.png",
        parts: [],
        position: 0,
      },
      {
        ...message([
          part(
            "answer",
            "text",
            "Start ![Start](/workspace/start.png)\n\nLogin ![Login](/workspace/login.png)",
            0,
          ),
        ]),
        id: "a1",
        position: 1,
        completed_at: "2026-10-30T10:00:05Z",
      },
    ];
    const releases: jest.Mock[] = [];
    const resolveMedia = jest.fn((path: string) => {
      const release = jest.fn();
      releases.push(release);
      return Promise.resolve({ uri: `file:///cache${path}`, release });
    });
    const view = render(
      <ThemeProvider>
        <ChatMessages
          messages={messages}
          resolveMedia={resolveMedia}
          mediaScopeKey="scope"
        />
      </ThemeProvider>,
    );
    fireEvent.press(
      await screen.findByRole("button", { name: "Open image preview Login" }),
    );

    // Every picture of the chat is one swipe or thumbnail away.
    const viewer = await screen.findByTestId("image-preview");
    const bar = () => screen.getByTestId("media-viewer-bar");
    expect(within(bar()).getByText("Login")).toBeTruthy();
    expect(
      within(viewer).getByRole("button", {
        name: "Show image 3 of 3, Login",
        selected: true,
      }),
    ).toBeTruthy();
    fireEvent.press(
      within(viewer).getByRole("button", {
        name: "Show image 1 of 3, mock.png",
      }),
    );
    expect(within(bar()).getByText("mock.png")).toBeTruthy();
    fireEvent(within(viewer).getByRole("adjustable"), "accessibilityAction", {
      nativeEvent: { actionName: "increment" },
    });
    expect(within(bar()).getByText("Start")).toBeTruthy();

    // Share hands the shown picture's file to the system share sheet.
    await waitFor(() => {
      expect(
        within(bar()).getByRole("button", { name: "Share" }),
      ).not.toBeDisabled();
    });
    fireEvent.press(within(bar()).getByRole("button", { name: "Share" }));
    await waitFor(() => {
      expect(Sharing.shareAsync).toHaveBeenCalledWith(
        "file:///cache/workspace/start.png",
        { dialogTitle: "Start" },
      );
    });

    // Swiping left pages on; tapping the picture hides and shows the bars.
    await actAsync(() => {
      fireGestureHandler(getByGestureTestId("image-preview-pan"), [
        { state: State.BEGAN, translationX: 0, velocityX: 0 },
        { state: State.ACTIVE, translationX: -40, velocityX: -900 },
        { state: State.ACTIVE, translationX: -160, velocityX: -900 },
        { state: State.END, translationX: -160, velocityX: -900 },
      ]);
    });
    await waitFor(() => {
      expect(within(bar()).getByText("Login")).toBeTruthy();
    });
    await actAsync(() => {
      fireGestureHandler(getByGestureTestId("image-preview-tap"), [
        { state: State.BEGAN },
        { state: State.ACTIVE },
        { state: State.END },
      ]);
    });
    await waitFor(() => {
      expect(screen.queryByTestId("media-viewer-bar")).toBeNull();
    });
    await actAsync(() => {
      fireGestureHandler(getByGestureTestId("image-preview-tap"), [
        { state: State.BEGAN },
        { state: State.ACTIVE },
        { state: State.END },
      ]);
    });
    await waitFor(() => {
      expect(bar()).toBeTruthy();
    });

    // Back closes the viewer and gives up its files.
    fireEvent.press(within(bar()).getByRole("button", { name: "Back" }));
    await waitFor(() => {
      expect(screen.queryByTestId("image-preview")).toBeNull();
    });
    view.unmount();
    for (const release of releases) expect(release).toHaveBeenCalledTimes(1);
  });
});
