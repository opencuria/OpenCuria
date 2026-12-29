import {
  mockSavedAccount,
  mockTranscript,
  mockController,
  mockUseSession,
  runningWorkspace,
  mockClient,
  sessionValue,
  publishSnapshot,
  resetMainScreenMocks,
  transcriptMedia,
} from "./MainScreen.fixtures";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react-native";
import type {
  HarnessConversation,
  HarnessSession,
} from "@opencuria/chat-core/harness";
import { ThemeProvider } from "../ui/theme";
import { MainScreen } from "./MainScreen";

beforeEach(resetMainScreenMocks);

/** Offline nothing asks the server. */
function expectNoServerRequests(client: ReturnType<typeof mockClient>) {
  expect(client.workspaces.list).not.toHaveBeenCalled();
  expect(client.conversations.list).not.toHaveBeenCalled();
  expect(client.harness.listEngines).not.toHaveBeenCalled();
  expect(client.scheduledTasks.list).not.toHaveBeenCalled();
  expect(mockController.openWorkspace).not.toHaveBeenCalled();
  expect(mockController.newChat).not.toHaveBeenCalled();
}

/** A prompt can be written, not sent; forking and editing need the server. */
function expectOfflineControls() {
  expect(screen.getByTestId("composer-state")).toHaveTextContent(
    "Ask OpenCuria|ready",
  );
  expect(screen.getByTestId("composer-send")).toHaveTextContent("no-send");
  expect(mockTranscript.props?.onFork).toBeUndefined();
  expect(mockTranscript.props?.onEdit).toBeUndefined();
  expect(screen.getByTestId("new-chat")).toBeDisabled();
  expect(screen.getByTestId("workspace-tools")).toBeDisabled();
}

describe("offline", () => {
  const savedRow = {
    session_id: "saved-chat",
    workspace_id: runningWorkspace.id,
    workspace_name: runningWorkspace.name,
    title: "Saved chat",
    status: "busy",
    mode: "build",
    agent_name: "build",
    model: "m",
    unread: true,
    updated_at: "2026-11-01T00:00:00Z",
    last_message_at: "2026-11-01T00:00:00Z",
  } as HarnessConversation;
  const savedSession = {
    id: "saved-chat",
    workspace_id: runningWorkspace.id,
    parent_id: null,
    title: "Saved chat",
    mode: "build",
    agent_name: "build",
    model: "m",
    status: "idle",
    cost: 0,
    tokens: {},
  } as HarnessSession;

  function saveChat() {
    mockSavedAccount.loadOverview.mockResolvedValue({
      workspaces: [runningWorkspace],
      conversations: [savedRow],
      savedAt: "2026-11-06T00:00:00Z",
    });
    mockSavedAccount.chats.mockResolvedValue([
      {
        sessionId: "saved-chat",
        workspaceId: runningWorkspace.id,
        conversation: savedRow,
        openedAt: "2026-11-06T00:00:00Z",
        savedAt: "2026-11-06T00:00:00Z",
      },
    ]);
    mockSavedAccount.loadChat.mockResolvedValue({
      session: savedSession,
      sessions: [savedSession],
      messages: [
        {
          id: "saved-message",
          session_id: "saved-chat",
          role: "assistant",
          content: "Saved answer",
          parts: [],
        },
      ],
      todos: [],
    });
  }

  it("opens the chat saved last and offers only what works without the server", async () => {
    const client = mockClient();
    saveChat();
    const retry = jest.fn(() => Promise.resolve());
    mockUseSession.mockReturnValue({
      ...sessionValue(client),
      offline: true,
      retry,
    });
    const tree = render(
      <ThemeProvider>
        <MainScreen />
      </ThemeProvider>,
    );

    await waitFor(() => {
      expect(screen.getByTestId("transcript-state")).toHaveTextContent(
        "Saved answer",
      );
    });
    expect(mockSavedAccount.loadChat).toHaveBeenCalledWith("saved-chat");
    expect(mockSavedAccount.markOpened).toHaveBeenCalledWith("saved-chat");
    expectNoServerRequests(client);
    expectOfflineControls();

    // The sidebar lists the saved chat, without live states, and the apps.
    fireEvent.press(screen.getByTestId("main-menu"));
    const drawer = within(screen.getByTestId("conversation-drawer"));
    expect(drawer.getByTestId("saved-chat")).toBeTruthy();
    expect(drawer.queryByTestId("inbox-saved-chat")).toBeNull();
    expect(drawer.queryByTestId("all-workspaces")).toBeNull();
    expect(drawer.queryByTestId("scheduled-tasks")).toBeNull();
    expect(drawer.getByTestId("apps")).toBeTruthy();

    // Pictures come from the copies saved with the chat.
    mockSavedAccount.media.mockResolvedValueOnce("file:///saved/shot.png");
    await expect(transcriptMedia()("/workspace/shot.png")).resolves.toBe(
      "file:///saved/shot.png",
    );
    expect(mockSavedAccount.media).toHaveBeenCalledWith(
      "saved-chat",
      "/workspace/shot.png",
    );
    await expect(
      transcriptMedia()("/workspace/missing.png"),
    ).rejects.toMatchObject({ retryable: false });
    // Saved copies show whatever their size.
    await expect(
      transcriptMedia().describe?.("/workspace/shot.png"),
    ).resolves.toBeNull();

    fireEvent.press(
      within(screen.getByTestId("offline-notice")).getByRole("button", {
        name: "Retry",
      }),
    );
    expect(retry).toHaveBeenCalled();
    tree.unmount();
  });

  it("saves the lists and the open chat online, and switches sources with the connection", async () => {
    const client = mockClient();
    client.conversations.list.mockResolvedValue([savedRow]);
    saveChat();
    mockUseSession.mockReturnValue(sessionValue(client));
    const tree = render(
      <ThemeProvider>
        <MainScreen />
      </ThemeProvider>,
    );
    await waitFor(() => {
      expect(mockSavedAccount.saveOverview).toHaveBeenCalledWith(
        [runningWorkspace],
        [savedRow],
      );
    });

    // Open the chat online: its transcript is saved shortly after.
    fireEvent.press(screen.getByTestId("main-menu"));
    fireEvent.press(
      within(screen.getByTestId("conversation-drawer")).getByTestId(
        "saved-chat",
      ),
    );
    await waitFor(() => {
      expect(mockController.openWorkspace).toHaveBeenCalledWith(
        runningWorkspace.id,
        "saved-chat",
      );
    });
    act(() => {
      publishSnapshot({
        workspaceId: runningWorkspace.id,
        activeSessionId: "saved-chat",
        activeSession: savedSession,
        sessions: [savedSession],
        messages: [
          {
            id: "live-message",
            session_id: "saved-chat",
            role: "assistant",
            content: "Live answer",
            parts: [],
          },
        ],
      });
    });
    await waitFor(
      () => {
        expect(mockSavedAccount.saveChat).toHaveBeenCalledWith(
          expect.objectContaining({
            session: savedSession,
            messages: [expect.objectContaining({ content: "Live answer" })],
          }),
          savedRow,
        );
      },
      { timeout: 3000 },
    );
    expect(screen.getByTestId("transcript-state")).toHaveTextContent(
      "Live answer",
    );

    // The connection goes: the same chat shows from what was saved.
    mockUseSession.mockReturnValue({
      ...sessionValue(client),
      offline: true,
    });
    tree.rerender(
      <ThemeProvider>
        <MainScreen />
      </ThemeProvider>,
    );
    await waitFor(() => {
      expect(screen.getByTestId("transcript-state")).toHaveTextContent(
        "Saved answer",
      );
    });
    expect(screen.getByTestId("offline-notice")).toBeTruthy();
    expect(mockSavedAccount.loadChat).toHaveBeenCalledWith("saved-chat");

    // It comes back: the server's chat takes over again.
    mockController.openWorkspace.mockClear();
    mockUseSession.mockReturnValue(sessionValue(client));
    tree.rerender(
      <ThemeProvider>
        <MainScreen />
      </ThemeProvider>,
    );
    await waitFor(() => {
      expect(mockController.openWorkspace).toHaveBeenCalledWith(
        runningWorkspace.id,
        "saved-chat",
      );
    });
    await waitFor(() => {
      expect(screen.getByTestId("transcript-state")).toHaveTextContent(
        "Live answer",
      );
    });
    expect(screen.queryByTestId("offline-notice")).toBeNull();
    tree.unmount();
  });

  it("keeps open workspace tools on screen until the connection is back", async () => {
    const client = mockClient();
    saveChat();
    mockUseSession.mockReturnValue(sessionValue(client));
    const tree = render(
      <ThemeProvider>
        <MainScreen />
      </ThemeProvider>,
    );
    await waitFor(() => {
      expect(screen.getByTestId("workspace-tools")).toBeEnabled();
    });
    fireEvent.press(screen.getByTestId("workspace-tools"));
    expect(screen.getByTestId("workspace-tools-sheet")).toBeTruthy();

    for (const offline of [true, false]) {
      mockUseSession.mockReturnValue({ ...sessionValue(client), offline });
      tree.rerender(
        <ThemeProvider>
          <MainScreen />
        </ThemeProvider>,
      );
      // The lists of the other source are in.
      await waitFor(() => {
        expect(screen.queryAllByTestId("offline-notice")).toHaveLength(
          offline ? 1 : 0,
        );
      });
      expect(screen.getByTestId("workspace-tools-sheet")).toBeTruthy();
    }
    tree.unmount();
  });
});
