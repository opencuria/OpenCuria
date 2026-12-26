import {
  mockNotificationState,
  mockConsumeTarget,
  mockTranscript,
  mockComposer,
  mockController,
  mockUseSession,
  runningWorkspace,
  mockClient,
  sessionValue,
  publishSnapshot,
  resetMainScreenMocks,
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
  HarnessMessage,
} from "@opencuria/chat-core/harness";
import { buildHarnessSession } from "@opencuria/chat-core/harness.fixtures";
import { actAsync, prop } from "../ui/testing.fixtures";
import { ThemeProvider } from "../ui/theme";
import { MainScreen } from "./MainScreen";

/** A finished assistant reply in the open chat. */
function reply(content: string): HarnessMessage {
  return {
    id: content,
    session_id: "old-chat",
    role: "assistant",
    content,
    parts: [],
  };
}

beforeEach(resetMainScreenMocks);

it("selects the initial ready workspace, creates a new chat and accepts the first send without loading Claude", async () => {
  const client = mockClient();
  mockUseSession.mockReturnValue(sessionValue(client));
  mockController.send.mockResolvedValue(
    buildHarnessSession({
      harness_id: "claude",
      mode: "plan",
      model: "claude-model",
      reasoning_effort: "high",
    }),
  );
  const tree = render(
    <ThemeProvider>
      <MainScreen />
    </ThemeProvider>,
  );

  await waitFor(() => {
    expect(mockController.newChat).toHaveBeenCalledWith(runningWorkspace.id);
  });
  expect(screen.getByTestId("composer-workspace")).toHaveTextContent(
    runningWorkspace.name,
  );
  expect(client.harness.listEngineModels).not.toHaveBeenCalledWith("claude");
  expect(client.harness.listEngineModels).toHaveBeenCalledWith("native");
  expect(client.harness.listAgentConfigs).toHaveBeenCalled();
  await waitFor(() => {
    expect(prop(screen.getByTestId("chat-settings"), "children")).toMatch(
      /^Native model/,
    );
  });

  fireEvent.press(screen.getByTestId("test-send"));
  await waitFor(() => {
    expect(mockController.send).toHaveBeenCalledWith(
      "hello from mobile",
      expect.objectContaining({
        harnessId: "native",
        mode: "build",
        model: "native-model",
        reasoningEffort: "medium",
        skillIds: [],
      }),
    );
  });
  // The next new chat, here or in the webapp, starts with what it ran with.
  await waitFor(() => {
    expect(client.harness.saveRecentModel).toHaveBeenCalledWith({
      model: "claude-model",
      effort: "high",
      harness_id: "claude",
      mode: "plan",
    });
  });
  tree.unmount();
});

it.each([
  { status: "stopped" as const },
  { runner_online: false },
  { active_operation: "capturing_image" },
  { intervention_required: true },
])("keeps an unavailable workspace blocked with %o", async (unavailable) => {
  const client = mockClient();
  client.workspaces.list.mockResolvedValue([
    { ...runningWorkspace, has_active_session: true, ...unavailable },
  ]);
  mockUseSession.mockReturnValue(sessionValue(client));
  const tree = render(
    <ThemeProvider>
      <MainScreen />
    </ThemeProvider>,
  );
  await waitFor(() => {
    expect(mockController.openWorkspace).toHaveBeenCalled();
  });
  await actAsync(() => {
    publishSnapshot({ workspaceId: runningWorkspace.id });
  });
  expect(mockController.newChat).not.toHaveBeenCalled();
  expect(screen.queryByTestId("workspace-status")).toBeNull();
  expect(screen.queryByTestId("runner-offline")).toBeNull();
  expect(screen.queryByTestId("subtask-readonly")).toBeNull();
  expect(screen.getByTestId("new-chat")).toBeDisabled();
  expect(screen.getByTestId("composer-state")).toHaveTextContent(/\|disabled$/);
  expect(
    screen.queryByText(
      /wait for the run to finish before starting another chat/i,
    ),
  ).toBeNull();
  fireEvent.press(screen.getByTestId("main-menu"));
  expect(screen.getByTestId("drawer-new-chat")).toBeDisabled();
  const workspaceButton = screen.queryByRole("button", {
    name: `New chat in ${runningWorkspace.name}`,
  });
  if (workspaceButton) expect(workspaceButton).toBeDisabled();
  expect(mockController.send).not.toHaveBeenCalled();
  tree.unmount();
});

it("guides through setup in place of the empty chat while there is no workspace", async () => {
  const client = mockClient();
  client.workspaces.list.mockResolvedValue([]);
  client.harness.listEngineModels.mockResolvedValue([]);
  mockUseSession.mockReturnValue(sessionValue(client));
  const tree = render(
    <ThemeProvider>
      <MainScreen />
    </ThemeProvider>,
  );
  await waitFor(() => {
    expect(mockTranscript.props?.emptyContent).toBeDefined();
  });
  const guide = mockTranscript.props?.emptyContent;
  expect(guide?.props.providerConnected).toBe(false);
  // Members (no admin role here) only get the steps they can take.
  expect(guide?.props.isAdmin).toBe(false);
  tree.unmount();
});

it("says why the workspace list is empty after a failed load and retries", async () => {
  const client = mockClient();
  client.workspaces.list.mockRejectedValueOnce(
    new Error("Network request failed"),
  );
  mockUseSession.mockReturnValue(sessionValue(client));
  const tree = render(
    <ThemeProvider>
      <MainScreen />
    </ThemeProvider>,
  );
  await waitFor(() => {
    expect(screen.getByText("Network request failed")).toBeTruthy();
  });
  fireEvent.press(screen.getByTestId("main-menu"));
  fireEvent.press(
    within(screen.getByTestId("conversation-drawer")).getByTestId(
      "all-workspaces",
    ),
  );
  const sheet = within(screen.getByTestId("workspace-picker-sheet"));
  expect(sheet.getByText("Couldn’t load workspaces")).toBeTruthy();
  expect(sheet.queryByText("No workspaces yet")).toBeNull();
  await actAsync(() => {
    fireEvent.press(sheet.getByRole("button", { name: "Retry" }));
  });
  await waitFor(() => {
    expect(sheet.getByTestId("form-section-running")).toBeTruthy();
  });
  expect(sheet.queryByText("Couldn’t load workspaces")).toBeNull();
  tree.unmount();
});

it("opens a cold-start notification after checking workspace and session access", async () => {
  const client = mockClient();
  mockNotificationState.target = {
    deviceId: "device",
    organizationId: "org-a",
    workspaceId: runningWorkspace.id,
    sessionId: "notified-session",
  };
  mockUseSession.mockReturnValue(sessionValue(client));
  const tree = render(
    <ThemeProvider>
      <MainScreen />
    </ThemeProvider>,
  );
  await waitFor(() => {
    expect(mockController.openWorkspace).toHaveBeenCalledWith(
      runningWorkspace.id,
      "notified-session",
    );
  });
  expect(client.workspaces.get).toHaveBeenCalledWith(runningWorkspace.id);
  expect(client.harness.listSessions).toHaveBeenCalledWith(runningWorkspace.id);
  expect(mockConsumeTarget).toHaveBeenCalled();
  tree.unmount();
});

it("rejects a deleted notification target without navigating", async () => {
  const client = mockClient();
  client.workspaces.get.mockRejectedValue({ status: 404 });
  mockNotificationState.target = {
    deviceId: "device",
    organizationId: "org-a",
    workspaceId: runningWorkspace.id,
    sessionId: "deleted-session",
  };
  mockUseSession.mockReturnValue(sessionValue(client));
  const tree = render(
    <ThemeProvider>
      <MainScreen />
    </ThemeProvider>,
  );
  await waitFor(() => {
    expect(mockConsumeTarget).toHaveBeenCalled();
  });
  expect(mockController.openWorkspace).not.toHaveBeenCalled();
  expect(
    screen.getByText(
      "This notification's conversation is no longer available.",
    ),
  ).toBeTruthy();
  tree.unmount();
});

it("ignores notification targets outside the selected organization", async () => {
  const client = mockClient();
  mockNotificationState.target = {
    deviceId: "device",
    organizationId: "other-org",
    workspaceId: runningWorkspace.id,
    sessionId: "notified-session",
  };
  mockUseSession.mockReturnValue(sessionValue(client));
  const tree = render(
    <ThemeProvider>
      <MainScreen />
    </ThemeProvider>,
  );
  await waitFor(() => {
    expect(mockController.newChat).toHaveBeenCalled();
  });
  expect(client.workspaces.get).not.toHaveBeenCalled();
  expect(mockController.openWorkspace).not.toHaveBeenCalled();
  expect(mockConsumeTarget).not.toHaveBeenCalled();
  tree.unmount();
});

it("keeps a ready workspace and sendable chat if the engine catalog fails", async () => {
  const client = mockClient();
  client.harness.listEngines.mockRejectedValue(new Error("Forbidden"));
  mockUseSession.mockReturnValue(sessionValue(client));
  const tree = render(
    <ThemeProvider>
      <MainScreen />
    </ThemeProvider>,
  );

  await waitFor(() => {
    expect(mockController.newChat).toHaveBeenCalledWith(runningWorkspace.id);
  });
  expect(screen.getByTestId("new-chat")).toBeEnabled();
  expect(screen.queryByTestId("catalog-warning")).toBeNull();
  fireEvent.press(screen.getByTestId("test-send"));
  await waitFor(() => {
    expect(mockController.send).toHaveBeenCalled();
  });
  tree.unmount();
});

it("opens Git, Desktop, Terminal and Files by pulling up at the end or from the header button", async () => {
  const client = mockClient();
  mockUseSession.mockReturnValue(sessionValue(client));
  const tree = render(
    <ThemeProvider>
      <MainScreen />
    </ThemeProvider>,
  );
  await waitFor(() => {
    expect(mockController.newChat).toHaveBeenCalled();
  });
  expect(screen.queryByTestId("workspace-tools-sheet")).toBeNull();

  fireEvent.press(screen.getByTestId("test-pull-up"));
  expect(screen.getByTestId("workspace-tools-sheet")).toBeTruthy();

  tree.unmount();
  const reopened = render(
    <ThemeProvider>
      <MainScreen />
    </ThemeProvider>,
  );
  await waitFor(() => {
    expect(screen.getByTestId("composer-state")).toHaveTextContent(
      "Ask OpenCuria|ready",
    );
  });
  fireEvent.press(screen.getByTestId("workspace-tools"));
  expect(screen.getByTestId("workspace-tools-sheet")).toBeTruthy();
  reopened.unmount();
});

it("opens the desktop an agent asked the user to take over, and Git again afterwards", async () => {
  const client = mockClient();
  mockUseSession.mockReturnValue(sessionValue(client));
  const tree = render(
    <ThemeProvider>
      <MainScreen />
    </ThemeProvider>,
  );
  await waitFor(() => {
    expect(mockController.newChat).toHaveBeenCalled();
  });
  act(() => {
    mockTranscript.props?.onOpenDesktop?.();
  });
  expect(screen.getByTestId("workspace-tools-sheet")).toHaveTextContent(
    `${runningWorkspace.name}:desktop:requested`,
  );
  // Closing ends the request; the next presentation starts on Git.
  fireEvent.press(screen.getByTestId("workspace-tools-sheet"));
  expect(screen.queryByTestId("workspace-tools-sheet")).toBeNull();
  fireEvent.press(screen.getByTestId("test-pull-up"));
  expect(screen.getByTestId("workspace-tools-sheet")).toHaveTextContent(
    `${runningWorkspace.name}:git`,
  );
  tree.unmount();
});

it("hides the previous chat during navigation and preserves the new transcript while it loads", async () => {
  const client = mockClient();
  client.conversations.list.mockResolvedValue([
    {
      session_id: "next-chat",
      workspace_id: runningWorkspace.id,
      workspace_name: runningWorkspace.name,
      title: "Next chat",
      status: "idle",
      unread: false,
      needs_attention: false,
      updated_at: "2026-01-01T00:00:00Z",
      last_message_at: "2026-01-01T00:00:00Z",
    } as HarnessConversation,
  ]);
  mockUseSession.mockReturnValue(sessionValue(client));
  const tree = render(
    <ThemeProvider>
      <MainScreen />
    </ThemeProvider>,
  );
  await waitFor(() => {
    expect(screen.getByTestId("composer-state")).toHaveTextContent(
      "Ask OpenCuria|ready",
    );
  });
  act(() => {
    publishSnapshot({
      activeSessionId: "old-chat",
      messages: [reply("Previous reply")],
    });
  });
  expect(screen.getByTestId("transcript-state")).toHaveTextContent(
    "Previous reply",
  );

  let finishNavigation!: () => void;
  mockController.openWorkspace.mockImplementationOnce(
    () =>
      new Promise<void>((resolve) => {
        finishNavigation = resolve;
      }),
  );
  fireEvent.press(screen.getByTestId("main-menu"));
  fireEvent.press(screen.getByTestId("next-chat"));
  const transcript = screen.getByTestId("transcript-state");
  expect(transcript).toHaveTextContent("Loading chat");
  expect(screen.queryByText("Previous reply")).toBeNull();
  act(() => {
    publishSnapshot({
      activeSessionId: "next-chat",
      messages: [],
      loading: true,
    });
  });
  expect(screen.getByTestId("transcript-state")).toBe(transcript);
  await actAsync(() => {
    publishSnapshot({
      messages: [reply("Next reply")],
      loading: false,
    });
    finishNavigation();
  });
  expect(screen.getByTestId("transcript-state")).toBe(transcript);
  expect(transcript).toHaveTextContent("Next reply");
  tree.unmount();
});

it("renders only the transcript for the tokens of a streaming reply", async () => {
  mockUseSession.mockReturnValue(sessionValue(mockClient()));
  render(
    <ThemeProvider>
      <MainScreen />
    </ThemeProvider>,
  );
  await waitFor(() => {
    expect(mockController.newChat).toHaveBeenCalled();
  });
  await actAsync(() => {
    publishSnapshot({ busy: true, messages: [reply("Hel")] });
  });
  const composerProps = mockComposer.onDraftChange;
  act(() => {
    publishSnapshot({ messages: [reply("Hello")] });
  });
  expect(screen.getByTestId("transcript-state")).toHaveTextContent("Hello");
  // The composer's handlers are new for every render of the screen.
  expect(mockComposer.onDraftChange).toBe(composerProps);
});

it("opens chat file links in the explorer viewer and closes back to chat", async () => {
  const client = mockClient();
  mockUseSession.mockReturnValue(sessionValue(client));
  render(
    <ThemeProvider>
      <MainScreen />
    </ThemeProvider>,
  );
  await waitFor(() => {
    expect(mockController.newChat).toHaveBeenCalledWith(runningWorkspace.id);
  });
  fireEvent.press(screen.getByTestId("test-file-link"));
  await screen.findByTestId("file-source");
  expect(screen.getByTestId("file-viewer")).toBeTruthy();
  expect(screen.queryByTestId("media-viewer-sheet")).toBeNull();
  expect(client.files.readBytes).toHaveBeenCalledWith(
    runningWorkspace.id,
    "/workspace/index.ts",
    { maxBytes: 1024 * 1024 },
  );
  fireEvent(screen.getByTestId("file-viewer"), "accessibilityEscape");
  expect(screen.queryByTestId("file-viewer")).toBeNull();
  expect(screen.getByTestId("transcript-state")).toBeTruthy();
});
