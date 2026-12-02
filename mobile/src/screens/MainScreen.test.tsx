import React from "react";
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
import type { ProviderModel } from "@opencuria/chat-core/harnessModels";
import type { Workspace } from "@opencuria/client/types/workspaces";
import { ThemeProvider } from "../ui/theme";
import { MainScreen } from "./MainScreen";
import { useSession } from "../state/session/SessionContext";
import type { NotificationState } from "../notifications/controller";

const mockNotificationState: NotificationState = {
  ready: false,
  busy: false,
  notifications: false,
  liveActivities: false,
  permissionGranted: false,
  capabilities: null,
  availability: null,
  error: null,
  target: null,
};
const mockConsumeTarget = jest.fn((target?: NotificationState["target"]) => {
  if (target && mockNotificationState.target !== target) return;
  mockNotificationState.target = null;
});
const mockNotificationController = {
  consumeTarget: mockConsumeTarget,
  live: { available: false },
};
jest.mock(
  "remend",
  () => ({ __esModule: true, default: (markdown: string) => markdown }),
  { virtual: true },
);

jest.mock("../notifications/NotificationContext", () => ({
  useNotifications: () => ({
    controller: mockNotificationController,
    state: mockNotificationState,
  }),
}));
jest.mock("../notifications/native", () => ({
  setViewedNotificationSession: jest.fn(),
}));
const mockSavedAccount = {
  loadDrafts: jest.fn(),
  saveDrafts: jest.fn(),
  loadOverview: jest.fn(),
  saveOverview: jest.fn(),
  chats: jest.fn(),
  loadChat: jest.fn(),
  markOpened: jest.fn(),
  saveChat: jest.fn(),
  saveMedia: jest.fn(),
  media: jest.fn(),
};
jest.mock("../offline/offlineStore", () => ({
  offlineStore: () => ({ account: () => mockSavedAccount }),
}));
jest.mock("../offline/useSavedChatCleanup", () => ({
  useSavedChatCleanup: jest.fn(),
}));
/** Dictation as the composer gets it; `useVoiceDictation` has its own tests. */
const mockVoice = { recording: null, clips: [], notice: null };
const mockUseVoiceDictation = jest.fn((_options: unknown) => mockVoice);
jest.mock("../voice/useVoiceDictation", () => ({
  useVoiceDictation: (options: unknown) => mockUseVoiceDictation(options),
}));
/** The composer's last draft handler, to type any text. */
const mockComposer: { onDraftChange?: (value: string) => void } = {};
/** The props the transcript got last, to call its handlers directly. */
const mockTranscript: {
  props?: {
    resolveMedia?: ((path: string) => Promise<unknown>) & {
      describe?: (path: string) => Promise<unknown>;
    };
    onFork?: unknown;
    onEdit?: (message: unknown) => void;
    editingMessageId?: string | null;
    emptyContent?: React.ReactElement<{
      providerConnected: boolean;
      isAdmin: boolean;
    }>;
  };
} = {};

const listeners = new Set<() => void>();
let snapshot = {
  sessions: [] as never[],
  messages: [] as never[],
  todos: [] as never[],
  permissions: [] as never[],
  questions: [] as never[],
  activeSessionId: null as string | null,
  activeSession: null,
  activeSessionLineage: [] as never[],
  workspaceId: null as string | null,
  loading: false,
  error: null as string | null,
  connected: true,
  busy: false,
};
const mockController = {
  subscribe: jest.fn((listener: () => void) => {
    listeners.add(listener);
    return () => listeners.delete(listener);
  }),
  getSnapshot: jest.fn(() => snapshot),
  dispose: jest.fn(),
  newChat: jest.fn(async (workspaceId: string) => {
    snapshot = {
      ...snapshot,
      workspaceId,
      activeSessionId: null,
      activeSession: null,
    };
    listeners.forEach((listener) => listener());
  }),
  openWorkspace: jest.fn().mockResolvedValue(undefined),
  openSession: jest.fn().mockResolvedValue(undefined),
  refresh: jest.fn().mockResolvedValue(undefined),
  send: jest.fn().mockResolvedValue({ mode: "build" }),
  abort: jest.fn().mockResolvedValue(null),
  edit: jest.fn().mockResolvedValue({}),
  fork: jest.fn().mockResolvedValue(null),
  requestPartDetail: jest.fn().mockResolvedValue({}),
  resolvePermission: jest.fn().mockResolvedValue(undefined),
  resolveQuestion: jest.fn().mockResolvedValue(undefined),
  rename: jest.fn().mockResolvedValue({}),
  delete: jest.fn().mockResolvedValue(undefined),
  steer: jest.fn().mockResolvedValue(undefined),
  stop: jest.fn().mockResolvedValue([]),
  withdrawSteer: jest.fn().mockResolvedValue(null),
  schedule: jest.fn().mockResolvedValue({}),
  reschedule: jest.fn().mockResolvedValue(undefined),
  withdrawScheduled: jest.fn().mockResolvedValue(null),
  sendScheduledNow: jest.fn().mockResolvedValue(undefined),
  dismissError: jest.fn(),
  previewPrompt: jest.fn(() => jest.fn()),
};
const mockUseSession = useSession as jest.MockedFunction<typeof useSession>;

jest.mock("expo-video", () => ({
  VideoView: () => null,
  useVideoPlayer: () => ({ play: jest.fn() }),
}));
jest.mock("react-native-safe-area-context", () => ({
  ...jest.requireActual("react-native-safe-area-context"),
  useSafeAreaInsets: () => ({ top: 0, bottom: 0, left: 0, right: 0 }),
}));
jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);
jest.mock("../state/chat/chatController", () => ({
  ChatController: jest.fn(() => mockController),
}));
jest.mock("../state/session/SessionContext", () => ({
  ...jest.requireActual("../state/session/SessionContext"),
  useSession: jest.fn(),
}));
function mockComponents() {
  const ReactRuntime = require("react") as typeof React;
  const { Pressable, Text, View } =
    require("react-native") as typeof import("react-native");
  return {
    ChatComposer: function MockComposer(props: {
      draft: string;
      settings?: { model?: string; effort?: string };
      workspace?: { name: string };
      placeholder?: string;
      disabled?: boolean;
      canSend?: boolean;
      missingModel?: boolean;
      onDraftChange: (value: string) => void;
      onSend: (value: {
        text: string;
        skillIds: string[];
        attachments: [];
      }) => Promise<void>;
      onSchedule?: (
        value: { text: string; skillIds: string[]; attachments: [] },
        sendAt: Date,
      ) => Promise<void>;
      onStop?: () => Promise<void>;
      steering?: boolean;
      queue?: { onEdit: (id: string) => Promise<void> };
      voice?: unknown;
    }) {
      mockComposer.onDraftChange = props.onDraftChange;
      return ReactRuntime.createElement(
        View,
        null,
        props.workspace
          ? ReactRuntime.createElement(
              Text,
              { testID: "composer-workspace" },
              props.workspace.name,
            )
          : null,
        ReactRuntime.createElement(
          Text,
          { testID: "composer-draft" },
          props.draft,
        ),
        ReactRuntime.createElement(
          Text,
          { testID: "chat-settings" },
          `${props.settings?.model ?? ""}|${props.settings?.effort ?? ""}`,
        ),
        ReactRuntime.createElement(
          Text,
          { testID: "composer-state" },
          `${props.placeholder ?? ""}|${props.disabled ? "disabled" : "ready"}`,
        ),
        ReactRuntime.createElement(
          Text,
          { testID: "composer-send" },
          props.canSend === false
            ? "no-send"
            : props.missingModel
              ? "needs-model"
              : "send",
        ),
        ReactRuntime.createElement(
          Pressable,
          {
            accessibilityRole: "button",
            testID: "test-send",
            onPress: () => {
              // The real composer takes a rejected send back into the field.
              void Promise.resolve(
                props.onSend({
                  text: "hello from mobile",
                  skillIds: [],
                  attachments: [],
                }),
              ).catch(() => undefined);
            },
          },
          ReactRuntime.createElement(Text, null, "Send"),
        ),
        ReactRuntime.createElement(
          Text,
          { testID: "composer-steering" },
          props.steering ? "steering" : "idle",
        ),
        ReactRuntime.createElement(Pressable, {
          testID: "test-schedule",
          onPress: () => {
            void props.onSchedule?.(
              { text: "later please", skillIds: [], attachments: [] },
              new Date("2099-01-02T08:00:00.000Z"),
            );
          },
        }),
        ReactRuntime.createElement(Pressable, {
          testID: "test-stop",
          onPress: () => {
            void props.onStop?.();
          },
        }),
        ReactRuntime.createElement(Pressable, {
          testID: "test-queue-edit",
          onPress: () => {
            void props.queue?.onEdit("later-1");
          },
        }),
      );
    },
    ChatLayout: ({
      children,
      composer,
      overlay,
    }: {
      children: React.ReactNode;
      composer?: React.ReactNode;
      overlay?: React.ReactNode;
    }) =>
      ReactRuntime.createElement(
        View,
        { testID: "chat-layout" },
        children,
        composer,
        overlay,
      ),
    ChatMessages: (props: {
      loading?: boolean;
      emptyText?: string;
      emptyContent?: React.ReactElement;
      resolveMedia?: (path: string) => Promise<unknown>;
      messages: { content: string }[];
      onEdit?: (message: unknown) => void;
      editingMessageId?: string | null;
      onPullUpAtEnd?: () => void;
      onOpenFile: (path: string) => void;
    }) => {
      mockTranscript.props = props;
      return ReactRuntime.createElement(
        View,
        null,
        ReactRuntime.createElement(
          Text,
          { testID: "transcript-state" },
          props.loading
            ? "Loading chat"
            : props.messages.map((item) => item.content).join("\n") ||
                (props.emptyText ?? "Empty chat"),
        ),
        props.onPullUpAtEnd
          ? ReactRuntime.createElement(Pressable, {
              testID: "test-pull-up",
              onPress: props.onPullUpAtEnd,
            })
          : null,
        ReactRuntime.createElement(Pressable, {
          testID: "test-file-link",
          onPress: () => props.onOpenFile("/workspace/index.ts"),
        }),
      );
    },
  };
}
jest.mock("../components/composer/ChatComposer", () => ({
  ChatComposer: mockComponents().ChatComposer,
}));
jest.mock("../components/ChatLayout", () => ({
  ...jest.requireActual("../components/ChatLayout"),
  ChatLayout: mockComponents().ChatLayout,
}));
jest.mock("../components/messages/ChatMessages", () => ({
  ChatMessages: mockComponents().ChatMessages,
}));
jest.mock("../tools/WorkspaceToolsSheet", () => {
  const ReactRuntime = require("react") as typeof React;
  const { Text } = require("react-native") as typeof import("react-native");
  return {
    WorkspaceToolsSheet: (props: {
      visible: boolean;
      workspaceName: string;
    }) =>
      props.visible
        ? ReactRuntime.createElement(
            Text,
            { testID: "workspace-tools-sheet" },
            props.workspaceName,
          )
        : null,
  };
});
jest.mock("../tools/git/gitController", () => ({
  releaseGitControllers: jest.fn(),
}));
jest.mock("../tools/terminal/terminalSession", () => ({
  releaseTerminalSessions: jest.fn(),
}));
jest.mock("../platform/media", () => ({
  MediaCache: jest.fn().mockImplementation(() => ({
    dispose: jest.fn(),
    describe: jest.fn().mockResolvedValue({ size: 1024, thumbnailUrl: "" }),
    resolvePinned: jest.fn(),
    openFile: jest.fn(),
    saveAttachment: jest.fn(),
  })),
}));
jest.mock("../platform/pickers", () => ({
  clearPickedPhotoCache: jest.fn(),
  pickDocuments: jest.fn().mockResolvedValue([]),
  pickPhoto: jest.fn().mockResolvedValue([]),
  uploadAttachments: jest.fn().mockResolvedValue([]),
}));

const runningWorkspace: Workspace = {
  id: "workspace-a",
  name: "Ready workspace",
  status: "running",
  runner_id: "runner",
  active_operation: null,
  runner_online: true,
  has_active_session: false,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};
const nativeModel: ProviderModel = {
  id: "native-model",
  name: "Native model",
  provider: "test",
  reasoning_efforts: ["low", "medium"],
  default_effort: "medium",
  supports_tools: true,
  context_length: 32000,
  max_output_tokens: 4000,
};

function mockClient() {
  const harness = {
    listEngines: jest.fn().mockResolvedValue([
      {
        id: "native",
        name: "OpenCuria",
        default_model: null,
        default_effort: null,
        connected: true,
        modes: ["build", "plan"],
      },
    ]),
    listEngineModels: jest.fn(async (engine: string) => {
      if (engine === "native") return [nativeModel];
      throw new Error("Catalog unavailable");
    }),
    listAgentConfigs: jest.fn().mockResolvedValue([
      {
        agent: "build",
        mode: "build",
        model: "unavailable-default",
        effort: "high",
      },
    ]),
    listRecentModels: jest.fn().mockResolvedValue([]),
    saveRecentModel: jest.fn().mockResolvedValue({
      model: "native-model",
      effort: "medium",
      last_used_at: "now",
    }),
    markRead: jest.fn().mockResolvedValue(undefined),
    listSessions: jest.fn().mockResolvedValue([{ id: "notified-session" }]),
    markUnread: jest.fn().mockResolvedValue(undefined),
    deleteSession: jest.fn().mockResolvedValue(undefined),
  };
  return {
    runners: { list: jest.fn().mockResolvedValue([]) },
    plugins: { list: jest.fn().mockResolvedValue([]) },
    credentials: { list: jest.fn().mockResolvedValue([]) },
    images: {
      listCaptured: jest.fn().mockResolvedValue([]),
      listDefinitions: jest.fn().mockResolvedValue([]),
      listRunnerBuilds: jest.fn().mockResolvedValue([]),
      createWorkspace: jest.fn(),
    },
    api: { baseUrl: "https://curia.example/api/v1" },
    realtime: {
      isConnected: true,
      subscribeWorkspace: jest.fn(() => jest.fn()),
      on: jest.fn(() => jest.fn()),
      onReconnect: jest.fn(() => jest.fn()),
    },
    harness,
    workspaces: {
      list: jest.fn().mockResolvedValue([runningWorkspace]),
      get: jest.fn().mockResolvedValue(runningWorkspace),
    },
    conversations: { list: jest.fn().mockResolvedValue([]) },
    skills: { list: jest.fn().mockResolvedValue([]) },
    scheduledTasks: {
      list: jest.fn().mockResolvedValue([]),
      runs: jest.fn().mockResolvedValue([]),
      create: jest.fn(),
    },
    files: {
      findFiles: jest.fn().mockResolvedValue({ paths: [] }),
      readBytes: jest.fn().mockResolvedValue({
        link: { size: 18 },
        bytes: new TextEncoder().encode("const answer = 42;"),
        truncated: false,
      }),
    },
  };
}

beforeEach(() => {
  mockNotificationState.target = null;
  jest.clearAllMocks();
  listeners.clear();
  mockTranscript.props = undefined;
  mockSavedAccount.loadDrafts.mockResolvedValue([]);
  mockSavedAccount.saveDrafts.mockResolvedValue(undefined);
  mockSavedAccount.loadOverview.mockResolvedValue(null);
  mockSavedAccount.saveOverview.mockResolvedValue(undefined);
  mockSavedAccount.chats.mockResolvedValue([]);
  mockSavedAccount.loadChat.mockResolvedValue(null);
  mockSavedAccount.markOpened.mockResolvedValue(undefined);
  mockSavedAccount.saveChat.mockResolvedValue(undefined);
  mockSavedAccount.saveMedia.mockResolvedValue(undefined);
  mockSavedAccount.media.mockResolvedValue(null);
  snapshot = {
    sessions: [],
    messages: [],
    todos: [],
    permissions: [],
    questions: [],
    activeSessionId: null,
    activeSession: null,
    activeSessionLineage: [],
    workspaceId: null,
    loading: false,
    error: null,
    connected: true,
    busy: false,
  };
  mockController.newChat.mockImplementation(async (workspaceId: string) => {
    snapshot = {
      ...snapshot,
      workspaceId,
      activeSessionId: null,
      activeSession: null,
      busy: false,
    };
    listeners.forEach((listener) => listener());
  });
  mockController.send.mockResolvedValue({ mode: "build" });
});

function sessionValue(client: ReturnType<typeof mockClient>) {
  return {
    booting: false,
    session: {
      serverUrl: "https://curia.example",
      accessToken: "a",
      refreshToken: "r",
      organizationId: "org-a",
    },
    client: client as never,
    user: {
      id: 1,
      email: "user@example.test",
      first_name: "User",
      last_name: "",
      organizations: [],
    },
    organizations: [],
    error: null,
    sessionExpired: false,
    offline: false,
    reconnecting: false,
    login: jest.fn(),
    retry: jest.fn(),
    signOut: jest.fn(),
    selectOrganization: jest.fn(),
    clearError: jest.fn(),
    registerResource: jest.fn(() => jest.fn()),
    registerForegroundRefresh: jest.fn(() => jest.fn()),
  };
}

it("selects the initial ready workspace, creates a new chat and accepts the first send without loading Claude", async () => {
  const client = mockClient();
  mockUseSession.mockReturnValue(sessionValue(client) as never);
  const tree = render(
    <ThemeProvider>
      <MainScreen />
    </ThemeProvider>,
  );

  await waitFor(() =>
    expect(mockController.newChat).toHaveBeenCalledWith(runningWorkspace.id),
  );
  expect(screen.getByTestId("composer-workspace")).toHaveTextContent(
    runningWorkspace.name,
  );
  expect(client.harness.listEngineModels).not.toHaveBeenCalledWith("claude");
  expect(client.harness.listEngineModels).toHaveBeenCalledWith("native");
  expect(client.harness.listAgentConfigs).toHaveBeenCalled();
  await waitFor(() =>
    expect(screen.getByTestId("chat-settings").props.children).toMatch(
      /^Native model/,
    ),
  );

  fireEvent.press(screen.getByTestId("test-send"));
  await waitFor(() =>
    expect(mockController.send).toHaveBeenCalledWith(
      "hello from mobile",
      expect.objectContaining({
        harnessId: "native",
        mode: "build",
        model: "native-model",
        reasoningEffort: "medium",
        skillIds: [],
      }),
    ),
  );
  tree.unmount();
});

const busySession = {
  id: "running-chat",
  workspace_id: runningWorkspace.id,
  title: "Running chat",
  harness_id: "native",
  model: nativeModel.id,
  mode: "build",
  status: "busy",
  skill_ids: [],
} as HarnessSession;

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
  mockUseSession.mockReturnValue(sessionValue(client) as never);
  const tree = render(
    <ThemeProvider>
      <MainScreen />
    </ThemeProvider>,
  );
  await waitFor(() => expect(mockController.openWorkspace).toHaveBeenCalled());
  await act(async () => {
    snapshot = { ...snapshot, workspaceId: runningWorkspace.id };
    listeners.forEach((listener) => listener());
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
  mockUseSession.mockReturnValue(sessionValue(client) as never);
  const tree = render(
    <ThemeProvider>
      <MainScreen />
    </ThemeProvider>,
  );
  await waitFor(() => expect(mockTranscript.props?.emptyContent).toBeDefined());
  const guide = mockTranscript.props!.emptyContent!;
  expect(guide.props.providerConnected).toBe(false);
  // Members (no admin role here) only get the steps they can take.
  expect(guide.props.isAdmin).toBe(false);
  tree.unmount();
});

it("says why the workspace list is empty after a failed load and retries", async () => {
  const client = mockClient();
  client.workspaces.list.mockRejectedValueOnce(
    new Error("Network request failed"),
  );
  mockUseSession.mockReturnValue(sessionValue(client) as never);
  const tree = render(
    <ThemeProvider>
      <MainScreen />
    </ThemeProvider>,
  );
  await waitFor(() =>
    expect(screen.getByText("Network request failed")).toBeTruthy(),
  );
  fireEvent.press(screen.getByTestId("main-menu"));
  fireEvent.press(
    within(screen.getByTestId("conversation-drawer")).getByTestId(
      "all-workspaces",
    ),
  );
  const sheet = within(screen.getByTestId("workspace-picker-sheet"));
  expect(sheet.getByText("Couldn’t load workspaces")).toBeTruthy();
  expect(sheet.queryByText("No workspaces yet")).toBeNull();
  await act(async () =>
    fireEvent.press(sheet.getByRole("button", { name: "Retry" })),
  );
  await waitFor(() =>
    expect(sheet.getByTestId("form-section-running")).toBeTruthy(),
  );
  expect(sheet.queryByText("Couldn’t load workspaces")).toBeNull();
  tree.unmount();
});

describe("drafts", () => {
  const idleChat = {
    ...busySession,
    id: "idle-chat",
    title: "Idle chat",
    status: "idle",
  } as HarnessSession;
  const claudeChat = {
    ...idleChat,
    id: "claude-chat",
    title: "Claude chat",
    harness_id: "claude",
  } as HarnessSession;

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
      async (workspaceId: string, sessionId?: string) => {
        const active = [idleChat, claudeChat].find(
          (chat) => chat.id === sessionId,
        );
        snapshot = {
          ...snapshot,
          workspaceId,
          sessions: [idleChat, claudeChat] as never[],
          activeSessionId: active?.id ?? null,
          activeSession: (active ?? null) as never,
        };
        listeners.forEach((listener) => listener());
      },
    );
    mockUseSession.mockReturnValue(sessionValue(client) as never);
    const tree = render(
      <ThemeProvider>
        <MainScreen />
      </ThemeProvider>,
    );
    await waitFor(() =>
      expect(mockController.newChat).toHaveBeenCalledWith(runningWorkspace.id),
    );
    return tree;
  }

  async function openChat(id: string) {
    fireEvent.press(screen.getByTestId("main-menu"));
    fireEvent.press(screen.getByTestId(id));
    await waitFor(() =>
      expect(mockController.openWorkspace).toHaveBeenLastCalledWith(
        runningWorkspace.id,
        id,
      ),
    );
  }

  const shownDraft = () => screen.getByTestId("composer-draft");
  const type = (text: string) => act(() => mockComposer.onDraftChange!(text));

  it("keeps a draft per chat and brings it back, as in the webapp", async () => {
    const tree = await renderWithChats();
    type("New chat idea");

    await openChat(claudeChat.id);
    await waitFor(() => expect(shownDraft()).toHaveTextContent(""));
    type("Answer for Claude");

    await openChat(idleChat.id);
    await waitFor(() => expect(shownDraft()).toHaveTextContent(""));
    type("Answer for the idle chat");

    fireEvent.press(screen.getByTestId("new-chat"));
    await waitFor(() =>
      expect(shownDraft()).toHaveTextContent("New chat idea"),
    );
    await openChat(claudeChat.id);
    await waitFor(() =>
      expect(shownDraft()).toHaveTextContent("Answer for Claude"),
    );

    // Leaving saves the drafts on the device, keyed like the webapp's.
    tree.unmount();
    await waitFor(() =>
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
      ),
    );
    expect(mockSavedAccount.saveDrafts.mock.lastCall?.[0]).toHaveLength(3);
  });

  it("keeps what is typed while a new chat is created with that chat", async () => {
    let created!: () => void;
    mockController.send.mockImplementation(
      () =>
        new Promise((resolve) => {
          created = () => {
            snapshot = {
              ...snapshot,
              sessions: [idleChat] as never[],
              activeSessionId: idleChat.id,
              activeSession: idleChat as never,
            };
            listeners.forEach((listener) => listener());
            resolve({ mode: "build" });
          };
        }),
    );
    const tree = await renderWithChats();
    fireEvent.press(screen.getByTestId("test-send"));
    await waitFor(() => expect(mockController.send).toHaveBeenCalled());
    type("Next question");

    await act(async () => created());
    expect(shownDraft()).toHaveTextContent("Next question");

    fireEvent.press(screen.getByTestId("new-chat"));
    await waitFor(() => expect(shownDraft()).toHaveTextContent(""));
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
    mockUseSession.mockReturnValue(sessionValue(client) as never);
    const tree = render(
      <ThemeProvider>
        <MainScreen />
      </ThemeProvider>,
    );
    await waitFor(() => expect(mockController.newChat).toHaveBeenCalled());
    fireEvent.press(screen.getByTestId("main-menu"));
    fireEvent.press(
      screen.getByTestId(`${unread ? "inbox-" : ""}existing-chat`),
    );
    await waitFor(() =>
      expect(mockController.openWorkspace).toHaveBeenCalledWith(
        workspaceId,
        "existing-chat",
      ),
    );
    expect(screen.queryByTestId("existing-chat")).toBeNull();
    tree.unmount();
  },
);

it("opens a cold-start notification after checking workspace and session access", async () => {
  const client = mockClient();
  mockNotificationState.target = {
    deviceId: "device",
    organizationId: "org-a",
    workspaceId: runningWorkspace.id,
    sessionId: "notified-session",
  };
  mockUseSession.mockReturnValue(sessionValue(client) as never);
  const tree = render(
    <ThemeProvider>
      <MainScreen />
    </ThemeProvider>,
  );
  await waitFor(() =>
    expect(mockController.openWorkspace).toHaveBeenCalledWith(
      runningWorkspace.id,
      "notified-session",
    ),
  );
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
  mockUseSession.mockReturnValue(sessionValue(client) as never);
  const tree = render(
    <ThemeProvider>
      <MainScreen />
    </ThemeProvider>,
  );
  await waitFor(() => expect(mockConsumeTarget).toHaveBeenCalled());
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
  mockUseSession.mockReturnValue(sessionValue(client) as never);
  const tree = render(
    <ThemeProvider>
      <MainScreen />
    </ThemeProvider>,
  );
  await waitFor(() => expect(mockController.newChat).toHaveBeenCalled());
  expect(client.workspaces.get).not.toHaveBeenCalled();
  expect(mockController.openWorkspace).not.toHaveBeenCalled();
  expect(mockConsumeTarget).not.toHaveBeenCalled();
  tree.unmount();
});

it("keeps a ready workspace and sendable chat if the engine catalog fails", async () => {
  const client = mockClient();
  client.harness.listEngines.mockRejectedValue(new Error("Forbidden"));
  mockUseSession.mockReturnValue(sessionValue(client) as never);
  const tree = render(
    <ThemeProvider>
      <MainScreen />
    </ThemeProvider>,
  );

  await waitFor(() =>
    expect(mockController.newChat).toHaveBeenCalledWith(runningWorkspace.id),
  );
  expect(screen.getByTestId("new-chat")).toBeEnabled();
  expect(screen.queryByTestId("catalog-warning")).toBeNull();
  fireEvent.press(screen.getByTestId("test-send"));
  await waitFor(() => expect(mockController.send).toHaveBeenCalled());
  tree.unmount();
});

it("opens Git, Desktop, Terminal and Files by pulling up at the end or from the header button", async () => {
  const client = mockClient();
  mockUseSession.mockReturnValue(sessionValue(client) as never);
  const tree = render(
    <ThemeProvider>
      <MainScreen />
    </ThemeProvider>,
  );
  await waitFor(() => expect(mockController.newChat).toHaveBeenCalled());
  expect(screen.queryByTestId("workspace-tools-sheet")).toBeNull();

  fireEvent.press(screen.getByTestId("test-pull-up"));
  expect(screen.getByTestId("workspace-tools-sheet")).toBeTruthy();

  tree.unmount();
  const reopened = render(
    <ThemeProvider>
      <MainScreen />
    </ThemeProvider>,
  );
  await waitFor(() =>
    expect(screen.getByTestId("composer-state")).toHaveTextContent(
      "Ask OpenCuria|ready",
    ),
  );
  fireEvent.press(screen.getByTestId("workspace-tools"));
  expect(screen.getByTestId("workspace-tools-sheet")).toBeTruthy();
  reopened.unmount();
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
  mockUseSession.mockReturnValue(sessionValue(client) as never);
  const tree = render(
    <ThemeProvider>
      <MainScreen />
    </ThemeProvider>,
  );
  await waitFor(() =>
    expect(screen.getByTestId("composer-state")).toHaveTextContent(
      "Ask OpenCuria|ready",
    ),
  );
  act(() => {
    snapshot = {
      ...snapshot,
      activeSessionId: "old-chat",
      messages: [{ content: "Previous reply" }] as never[],
    };
    listeners.forEach((listener) => listener());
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
    snapshot = {
      ...snapshot,
      activeSessionId: "next-chat",
      messages: [],
      loading: true,
    };
    listeners.forEach((listener) => listener());
  });
  expect(screen.getByTestId("transcript-state")).toBe(transcript);
  await act(async () => {
    snapshot = {
      ...snapshot,
      messages: [{ content: "Next reply" }] as never[],
      loading: false,
    };
    listeners.forEach((listener) => listener());
    finishNavigation();
  });
  expect(screen.getByTestId("transcript-state")).toBe(transcript);
  expect(transcript).toHaveTextContent("Next reply");
  tree.unmount();
});

it("opens chat file links in the explorer viewer and closes back to chat", async () => {
  const client = mockClient();
  mockUseSession.mockReturnValue(sessionValue(client) as never);
  render(
    <ThemeProvider>
      <MainScreen />
    </ThemeProvider>,
  );
  await waitFor(() =>
    expect(mockController.newChat).toHaveBeenCalledWith(runningWorkspace.id),
  );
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
    const retry = jest.fn().mockResolvedValue(undefined);
    mockUseSession.mockReturnValue({
      ...sessionValue(client),
      offline: true,
      retry,
    } as never);
    const tree = render(
      <ThemeProvider>
        <MainScreen />
      </ThemeProvider>,
    );

    await waitFor(() =>
      expect(screen.getByTestId("transcript-state")).toHaveTextContent(
        "Saved answer",
      ),
    );
    expect(mockSavedAccount.loadChat).toHaveBeenCalledWith("saved-chat");
    expect(mockSavedAccount.markOpened).toHaveBeenCalledWith("saved-chat");
    // Nothing asks the server.
    expect(client.workspaces.list).not.toHaveBeenCalled();
    expect(client.conversations.list).not.toHaveBeenCalled();
    expect(client.harness.listEngines).not.toHaveBeenCalled();
    expect(client.scheduledTasks.list).not.toHaveBeenCalled();
    expect(mockController.openWorkspace).not.toHaveBeenCalled();
    expect(mockController.newChat).not.toHaveBeenCalled();
    // A prompt can be written, not sent; forking and editing need the server.
    expect(screen.getByTestId("composer-state")).toHaveTextContent(
      "Ask OpenCuria|ready",
    );
    expect(screen.getByTestId("composer-send")).toHaveTextContent("no-send");
    expect(mockTranscript.props?.onFork).toBeUndefined();
    expect(mockTranscript.props?.onEdit).toBeUndefined();
    expect(screen.getByTestId("new-chat")).toBeDisabled();
    expect(screen.getByTestId("workspace-tools")).toBeDisabled();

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
    await expect(
      mockTranscript.props!.resolveMedia!("/workspace/shot.png"),
    ).resolves.toBe("file:///saved/shot.png");
    expect(mockSavedAccount.media).toHaveBeenCalledWith(
      "saved-chat",
      "/workspace/shot.png",
    );
    await expect(
      mockTranscript.props!.resolveMedia!("/workspace/missing.png"),
    ).rejects.toMatchObject({ retryable: false });
    // Saved copies show whatever their size.
    await expect(
      mockTranscript.props!.resolveMedia!.describe!("/workspace/shot.png"),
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
    mockUseSession.mockReturnValue(sessionValue(client) as never);
    const tree = render(
      <ThemeProvider>
        <MainScreen />
      </ThemeProvider>,
    );
    await waitFor(() =>
      expect(mockSavedAccount.saveOverview).toHaveBeenCalledWith(
        [runningWorkspace],
        [savedRow],
      ),
    );

    // Open the chat online: its transcript is saved shortly after.
    fireEvent.press(screen.getByTestId("main-menu"));
    fireEvent.press(
      within(screen.getByTestId("conversation-drawer")).getByTestId(
        "saved-chat",
      ),
    );
    await waitFor(() =>
      expect(mockController.openWorkspace).toHaveBeenCalledWith(
        runningWorkspace.id,
        "saved-chat",
      ),
    );
    act(() => {
      snapshot = {
        ...snapshot,
        workspaceId: runningWorkspace.id,
        activeSessionId: "saved-chat",
        activeSession: savedSession as never,
        sessions: [savedSession] as never[],
        messages: [
          {
            id: "live-message",
            session_id: "saved-chat",
            role: "assistant",
            content: "Live answer",
            parts: [],
          },
        ] as never[],
      };
      listeners.forEach((listener) => listener());
    });
    await waitFor(
      () =>
        expect(mockSavedAccount.saveChat).toHaveBeenCalledWith(
          expect.objectContaining({
            session: savedSession,
            messages: [expect.objectContaining({ content: "Live answer" })],
          }),
          savedRow,
        ),
      { timeout: 3000 },
    );
    expect(screen.getByTestId("transcript-state")).toHaveTextContent(
      "Live answer",
    );

    // The connection goes: the same chat shows from what was saved.
    mockUseSession.mockReturnValue({
      ...sessionValue(client),
      offline: true,
    } as never);
    tree.rerender(
      <ThemeProvider>
        <MainScreen />
      </ThemeProvider>,
    );
    await waitFor(() =>
      expect(screen.getByTestId("transcript-state")).toHaveTextContent(
        "Saved answer",
      ),
    );
    expect(screen.getByTestId("offline-notice")).toBeTruthy();
    expect(mockSavedAccount.loadChat).toHaveBeenCalledWith("saved-chat");

    // It comes back: the server's chat takes over again.
    mockController.openWorkspace.mockClear();
    mockUseSession.mockReturnValue(sessionValue(client) as never);
    tree.rerender(
      <ThemeProvider>
        <MainScreen />
      </ThemeProvider>,
    );
    await waitFor(() =>
      expect(mockController.openWorkspace).toHaveBeenCalledWith(
        runningWorkspace.id,
        "saved-chat",
      ),
    );
    await waitFor(() =>
      expect(screen.getByTestId("transcript-state")).toHaveTextContent(
        "Live answer",
      ),
    );
    expect(screen.queryByTestId("offline-notice")).toBeNull();
    tree.unmount();
  });
});

describe("steering and send later", () => {
  async function renderOpenChat(status: "busy" | "idle") {
    const client = mockClient();
    mockUseSession.mockReturnValue(sessionValue(client) as never);
    const tree = render(
      <ThemeProvider>
        <MainScreen />
      </ThemeProvider>,
    );
    await waitFor(() => expect(mockController.newChat).toHaveBeenCalled());
    await act(async () => {
      snapshot = {
        ...snapshot,
        activeSessionId: "session-a",
        activeSession: {
          id: "session-a",
          workspace_id: runningWorkspace.id,
          title: "Release notes",
          harness_id: "native",
          model: "native-model",
          reasoning_effort: "medium",
          mode: "build",
          status,
          skill_ids: [],
        } as never,
        busy: status === "busy",
      };
      listeners.forEach((listener) => listener());
    });
    return { client, tree };
  }

  it("steers a running chat and gives queued messages back on stop", async () => {
    const { tree } = await renderOpenChat("busy");
    expect(screen.getByTestId("composer-steering")).toHaveTextContent(
      "steering",
    );
    expect(screen.getByTestId("composer-state")).toHaveTextContent(
      "Steer the agent…|ready",
    );

    fireEvent.press(screen.getByTestId("test-send"));
    await waitFor(() =>
      expect(mockController.steer).toHaveBeenCalledWith(
        "hello from mobile",
        expect.objectContaining({ harnessId: "native", skillIds: [] }),
      ),
    );
    expect(mockController.send).not.toHaveBeenCalled();

    mockController.stop.mockResolvedValueOnce(["Use pnpm", "Add tests"]);
    fireEvent.press(screen.getByTestId("test-stop"));
    await waitFor(() =>
      expect(screen.getByTestId("composer-draft")).toHaveTextContent(
        "Use pnpm Add tests",
      ),
    );
    tree.unmount();
  });

  it("schedules into an open chat and edits a scheduled message back into the draft", async () => {
    const { tree } = await renderOpenChat("idle");
    expect(screen.getByTestId("composer-steering")).toHaveTextContent("idle");

    fireEvent.press(screen.getByTestId("test-schedule"));
    await waitFor(() =>
      expect(mockController.schedule).toHaveBeenCalledWith(
        "later please",
        new Date("2099-01-02T08:00:00.000Z"),
        expect.objectContaining({ harnessId: "native", mode: "build" }),
      ),
    );

    mockController.withdrawScheduled.mockResolvedValueOnce({
      id: "later-1",
      content: "Check the deploy",
      skill_ids: [],
    });
    fireEvent.press(screen.getByTestId("test-queue-edit"));
    await waitFor(() =>
      expect(screen.getByTestId("composer-draft")).toHaveTextContent(
        "Check the deploy",
      ),
    );
    expect(mockController.withdrawScheduled).toHaveBeenCalledWith("later-1");
    tree.unmount();
  });
});
