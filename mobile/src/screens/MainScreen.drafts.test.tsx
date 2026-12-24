import {
  mockSavedAccount,
  mockComposer,
  mockController,
  mockUseSession,
  runningWorkspace,
  nativeModel,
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
} from "@testing-library/react-native";
import type {
  HarnessConversation,
  HarnessSession,
} from "@opencuria/chat-core/harness";
import * as conversationGroups from "@opencuria/chat-core/conversationGroups";
import { buildHarnessSession } from "@opencuria/chat-core/harness.fixtures";
import { actAsync } from "../ui/testing.fixtures";
import { ThemeProvider } from "../ui/theme";
import { MainScreen } from "./MainScreen";

beforeEach(resetMainScreenMocks);

const busySession = buildHarnessSession({
  id: "running-chat",
  workspace_id: runningWorkspace.id,
  title: "Running chat",
  harness_id: "native",
  model: nativeModel.id,
  mode: "build",
  status: "busy",
  skill_ids: [],
});

describe("drafts", () => {
  const idleChat: HarnessSession = {
    ...busySession,
    id: "idle-chat",
    title: "Idle chat",
    status: "idle",
  };
  const claudeChat: HarnessSession = {
    ...idleChat,
    id: "claude-chat",
    title: "Claude chat",
    harness_id: "claude",
  };

  function conversationRow(chat: HarnessSession): HarnessConversation {
    return {
      session_id: chat.id,
      workspace_id: runningWorkspace.id,
      workspace_name: runningWorkspace.name,
      title: chat.title,
      status: "idle",
      unread: false,
      needs_attention: false,
      updated_at: "2026-01-01T00:00:00Z",
      last_message_at: "2026-01-01T00:00:00Z",
    } as HarnessConversation;
  }

  async function renderWithChats() {
    const client = mockClient();
    client.conversations.list.mockResolvedValue([
      conversationRow(idleChat),
      conversationRow(claudeChat),
    ]);
    mockController.openWorkspace.mockImplementation(
      (workspaceId: string, sessionId?: string) => {
        const active = [idleChat, claudeChat].find(
          (chat) => chat.id === sessionId,
        );
        publishSnapshot({
          workspaceId,
          sessions: [idleChat, claudeChat],
          activeSessionId: active?.id ?? null,
          activeSession: active ?? null,
        });
        return Promise.resolve();
      },
    );
    mockUseSession.mockReturnValue(sessionValue(client));
    const tree = render(
      <ThemeProvider>
        <MainScreen />
      </ThemeProvider>,
    );
    await waitFor(() => {
      expect(mockController.newChat).toHaveBeenCalledWith(runningWorkspace.id);
    });
    return tree;
  }

  async function openChat(id: string) {
    fireEvent.press(screen.getByTestId("main-menu"));
    fireEvent.press(screen.getByTestId(id));
    await waitFor(() => {
      expect(mockController.openWorkspace).toHaveBeenLastCalledWith(
        runningWorkspace.id,
        id,
      );
    });
  }

  const shownDraft = () => screen.getByTestId("composer-draft");
  const type = (text: string) => {
    act(() => {
      mockComposer.onDraftChange?.(text);
    });
  };

  it("leaves the sidebar as it is while the user types", async () => {
    const tree = await renderWithChats();
    fireEvent.press(screen.getByTestId("main-menu"));
    await screen.findByTestId(idleChat.id);
    const time = jest.spyOn(conversationGroups, "formatTimeAgo");
    const now = jest.spyOn(Date, "now").mockReturnValue(Date.now());
    try {
      type("A");
      time.mockClear();
      type("Answer");
      expect(shownDraft()).toHaveTextContent("Answer");
      expect(time).not.toHaveBeenCalled();
      // A minute later, the next change also updates the relative times.
      now.mockReturnValue(Date.now() + 60_000);
      type("Answer it");
      expect(time).toHaveBeenCalled();
    } finally {
      time.mockRestore();
      now.mockRestore();
    }
    tree.unmount();
  });

  it("keeps a draft per chat and brings it back, as in the webapp", async () => {
    const tree = await renderWithChats();
    type("New chat idea");

    await openChat(claudeChat.id);
    await waitFor(() => {
      expect(shownDraft()).toHaveTextContent("");
    });
    type("Answer for Claude");

    await openChat(idleChat.id);
    await waitFor(() => {
      expect(shownDraft()).toHaveTextContent("");
    });
    type("Answer for the idle chat");

    fireEvent.press(screen.getByTestId("new-chat"));
    await waitFor(() => {
      expect(shownDraft()).toHaveTextContent("New chat idea");
    });
    await openChat(claudeChat.id);
    await waitFor(() => {
      expect(shownDraft()).toHaveTextContent("Answer for Claude");
    });

    // Leaving saves the drafts on the device, keyed like the webapp's.
    tree.unmount();
    await waitFor(() => {
      expect(mockSavedAccount.saveDrafts).toHaveBeenLastCalledWith(
        expect.arrayContaining([
          expect.objectContaining({
            key: "chat-input-workspace-a-default-native",
            text: "New chat idea",
          }),
          expect.objectContaining({
            key: "chat-input-workspace-a-claude-chat-claude",
            text: "Answer for Claude",
          }),
          expect.objectContaining({
            key: "chat-input-workspace-a-idle-chat-native",
            text: "Answer for the idle chat",
          }),
        ]),
      );
    });
    expect(mockSavedAccount.saveDrafts.mock.lastCall?.[0]).toHaveLength(3);
  });

  it("keeps what is typed while a new chat is created with that chat", async () => {
    let created!: () => void;
    mockController.send.mockImplementation(
      () =>
        new Promise((resolve) => {
          created = () => {
            publishSnapshot({
              sessions: [idleChat],
              activeSessionId: idleChat.id,
              activeSession: idleChat,
            });
            resolve({ mode: "build" });
          };
        }),
    );
    const tree = await renderWithChats();
    fireEvent.press(screen.getByTestId("test-send"));
    await waitFor(() => {
      expect(mockController.send).toHaveBeenCalled();
    });
    type("Next question");

    await actAsync(() => {
      created();
    });
    expect(shownDraft()).toHaveTextContent("Next question");

    fireEvent.press(screen.getByTestId("new-chat"));
    await waitFor(() => {
      expect(shownDraft()).toHaveTextContent("");
    });
    tree.unmount();
  });
});

it.each([
  ["the current workspace", "workspace-a", false],
  ["another workspace", "workspace-b", false],
  ["the inbox", "workspace-b", true],
])(
  "opens an existing chat from %s and closes the sidebar",
  async (_, workspaceId, unread) => {
    const client = mockClient();
    client.workspaces.list.mockResolvedValue([
      runningWorkspace,
      { ...runningWorkspace, id: "workspace-b", name: "Other workspace" },
    ]);
    client.conversations.list.mockResolvedValue([
      {
        session_id: "existing-chat",
        workspace_id: workspaceId,
        workspace_name: "Workspace",
        title: "Existing chat",
        status: "idle",
        unread,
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
      expect(mockController.newChat).toHaveBeenCalled();
    });
    fireEvent.press(screen.getByTestId("main-menu"));
    fireEvent.press(
      screen.getByTestId(`${unread ? "inbox-" : ""}existing-chat`),
    );
    await waitFor(() => {
      expect(mockController.openWorkspace).toHaveBeenCalledWith(
        workspaceId,
        "existing-chat",
      );
    });
    expect(screen.queryByTestId("existing-chat")).toBeNull();
    tree.unmount();
  },
);
