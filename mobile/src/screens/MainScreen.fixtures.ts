/*
 * Doubles shared by the MainScreen tests: native modules, stores, the chat
 * controller and the session. Import this module before ./MainScreen so its
 * jest.mock calls apply.
 */
import React from "react";
import type { ProviderModel } from "@opencuria/chat-core/harnessModels";
import type { Workspace } from "@opencuria/client/types/workspaces";
import { useSession } from "../state/session/SessionContext";
import type { NotificationState } from "../notifications/controller";
import { buildHarnessSession } from "@opencuria/chat-core/harness.fixtures";
import { buildProviderModel } from "@opencuria/chat-core/harnessModels.fixtures";
import { buildWorkspace } from "@opencuria/client/types/workspaces.fixtures";
import type { OpenCuriaClient } from "@opencuria/client/client";
import { buildClient } from "@opencuria/client/client.fixtures";
import { buildSessionValue } from "../state/session/sessionValue.fixtures";
import type { ChatController } from "../state/chat/chatController";
import {
  EMPTY_CHAT,
  type ChatControllerSnapshot,
} from "../state/chat/chatSnapshot";

type Fixtures = typeof import("../ui/testing.fixtures");

export const mockNotificationState: NotificationState = {
  ready: false,
  busy: false,
  notifications: false,
  liveActivities: false,
  liveActivityStarts: false,
  permission: "denied",
  capabilities: null,
  availability: null,
  error: null,
  target: null,
};
export const mockConsumeTarget = jest.fn(
  (target?: NotificationState["target"]) => {
    if (target && mockNotificationState.target !== target) return;
    mockNotificationState.target = null;
  },
);
export const mockRunSent = jest.fn();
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
  runSent: mockRunSent,
  useNotifications: () => ({
    controller: mockNotificationController,
    state: mockNotificationState,
  }),
}));
jest.mock("../notifications/native", () => ({
  setViewedNotificationSession: jest.fn(),
}));
export const mockSavedAccount = {
  loadDrafts: jest.fn(),
  saveDrafts: jest.fn<Promise<void>, [unknown[]]>(),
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
const mockUseVoiceDictation = jest.fn<typeof mockVoice, [unknown]>(
  () => mockVoice,
);
jest.mock("../voice/useVoiceDictation", () => ({
  useVoiceDictation: (options: unknown) => mockUseVoiceDictation(options),
}));
/** The composer's last draft handler, to type any text. */
export const mockComposer: { onDraftChange?: (value: string) => void } = {};
/** What the mocked transcript gets of the transcript's props. */
interface TranscriptProps {
  loading?: boolean | undefined;
  emptyText?: string | undefined;
  emptyContent?:
    | React.ReactElement<{ providerConnected: boolean; isAdmin: boolean }>
    | undefined;
  resolveMedia?:
    | (((path: string) => Promise<unknown>) & {
        describe?: (path: string) => Promise<unknown>;
      })
    | undefined;
  messages: { content: string }[];
  onFork?: unknown;
  onEdit?: ((message: unknown) => void) | undefined;
  editingMessageId?: string | null | undefined;
  onPullUpAtEnd?: (() => void) | undefined;
  onOpenDesktop?: (() => void) | undefined;
  onOpenFile: (path: string) => void;
}
/** The props the transcript got last, to call its handlers directly. */
export const mockTranscript: { props?: TranscriptProps | undefined } = {};

const listeners = new Set<() => void>();
let snapshot: ChatControllerSnapshot = { ...EMPTY_CHAT, connected: true };
export const mockController = {
  subscribe: jest.fn((listener: () => void) => {
    listeners.add(listener);
    return () => listeners.delete(listener);
  }),
  getSnapshot: jest.fn(() => snapshot),
  dispose: jest.fn(),
  newChat: jest.fn((workspaceId: string) => {
    snapshot = {
      ...snapshot,
      workspaceId,
      activeSessionId: null,
      activeSession: null,
    };
    listeners.forEach((listener) => {
      listener();
    });
    return Promise.resolve();
  }),
  openWorkspace: jest.fn().mockResolvedValue(undefined),
  openSession: jest.fn().mockResolvedValue(undefined),
  refresh: jest.fn().mockResolvedValue(undefined),
  send: jest.fn(),
  edit: jest.fn(),
  fork: jest.fn().mockResolvedValue(null),
  requestPartDetail: jest.fn().mockResolvedValue({}),
  resolvePermission: jest.fn().mockResolvedValue(undefined),
  resolveQuestion: jest.fn().mockResolvedValue(undefined),
  rename: jest.fn().mockResolvedValue({}),
  delete: jest.fn().mockResolvedValue(undefined),
  steer: jest.fn().mockResolvedValue(undefined),
  stop: jest.fn().mockResolvedValue(undefined),
  withdrawSteer: jest.fn().mockResolvedValue(undefined),
  schedule: jest.fn().mockResolvedValue({}),
  reschedule: jest.fn().mockResolvedValue(undefined),
  scheduleChat: jest.fn().mockResolvedValue({}),
  withdrawScheduled: jest.fn().mockResolvedValue(undefined),
  deleteScheduled: jest.fn().mockResolvedValue(undefined),
  sendScheduledNow: jest.fn().mockResolvedValue(undefined),
  dismissError: jest.fn(),
  previewPrompt: jest.fn(() => jest.fn()),
  resumeMessages: jest
    .fn<
      ReturnType<ChatController["resumeMessages"]>,
      Parameters<ChatController["resumeMessages"]>
    >()
    .mockResolvedValue(undefined),
};
export const mockUseSession = jest.mocked(useSession);

jest.mock("expo-video", () => ({
  VideoView: () => null,
  useVideoPlayer: () => ({ play: jest.fn() }),
}));
jest.mock("react-native-safe-area-context", () => ({
  ...jest.requireActual<typeof import("react-native-safe-area-context")>(
    "react-native-safe-area-context",
  ),
  ...jest.requireActual<Fixtures>("../ui/testing.fixtures").noSafeAreaInsets(),
}));
jest.mock("lucide-react-native", () =>
  jest.requireActual<Fixtures>("../ui/testing.fixtures").lucideIconsHidden(),
);
jest.mock("../state/chat/chatController", () => ({
  ChatController: jest.fn(() => mockController),
}));
jest.mock("../state/session/SessionContext", () => ({
  ...jest.requireActual<typeof import("../state/session/SessionContext")>(
    "../state/session/SessionContext",
  ),
  useSession: jest.fn(),
}));
/** The mocked composer's placeholder and whether it takes input. */
function composerState(props: {
  placeholder?: string | undefined;
  disabled?: boolean | undefined;
}): string {
  return `${props.placeholder ?? ""}|${props.disabled ? "disabled" : "ready"}`;
}

/** What the mocked composer's send button would do. */
function sendState(props: {
  canSend?: boolean | undefined;
  missingModel?: boolean | undefined;
}): string {
  if (props.canSend === false) return "no-send";
  return props.missingModel ? "needs-model" : "send";
}

function mockComponents() {
  const ReactRuntime = require("react") as typeof React;
  const { Pressable, Text, View } =
    require("react-native") as typeof import("react-native");
  function MockComposer(props: {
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
        composerState(props),
      ),
      ReactRuntime.createElement(
        Text,
        { testID: "composer-send" },
        sendState(props),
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
  }
  return {
    ChatComposer: MockComposer,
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
    ChatMessages: (props: TranscriptProps) => {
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
          onPress: () => {
            props.onOpenFile("/workspace/index.ts");
          },
        }),
      );
    },
  };
}
jest.mock("../components/composer/ChatComposer", () => ({
  ChatComposer: mockComponents().ChatComposer,
}));
jest.mock("../components/ChatLayout", () => ({
  ...jest.requireActual<typeof import("../components/ChatLayout")>(
    "../components/ChatLayout",
  ),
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
      onClose: () => void;
      initialTool?: string;
      desktopControlRequested?: boolean;
    }) =>
      props.visible
        ? ReactRuntime.createElement(
            Text,
            { testID: "workspace-tools-sheet", onPress: props.onClose },
            `${props.workspaceName}:${props.initialTool ?? "git"}${props.desktopControlRequested ? ":requested" : ""}`,
          )
        : null,
  };
});
jest.mock("../tools/git/gitController", () => ({
  releaseGitControllers: jest.fn(),
}));
jest.mock("../tools/terminal/terminalSession", () => ({
  releaseTerminalSessions: jest.fn(),
  leaveTerminalSessions: jest.fn(),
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

export const runningWorkspace: Workspace = buildWorkspace({
  id: "workspace-a",
  name: "Ready workspace",
  runner_id: "runner",
});
export const nativeModel: ProviderModel = buildProviderModel({
  id: "native-model",
  name: "Native model",
  provider: "test",
  reasoning_efforts: ["low", "medium"],
  default_effort: "medium",
  supports_tools: true,
  context_length: 32000,
  max_output_tokens: 4000,
});

export function mockClient() {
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
    listEngineModels: jest.fn((engine: string) =>
      engine === "native"
        ? Promise.resolve([nativeModel])
        : Promise.reject(new Error("Catalog unavailable")),
    ),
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
      harness_id: "native",
      mode: "build",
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

/** The media resolver the transcript got last; the test fails without one. */
export function transcriptMedia(): NonNullable<
  TranscriptProps["resolveMedia"]
> {
  const resolve = mockTranscript.props?.resolveMedia;
  if (!resolve) throw new Error("The transcript got no media resolver.");
  return resolve;
}

/** Replaces fields of the chat snapshot and notifies its subscribers. */
export function publishSnapshot(patch: Partial<ChatControllerSnapshot>): void {
  snapshot = { ...snapshot, ...patch };
  listeners.forEach((listener) => {
    listener();
  });
}

/** Restores every double to an empty, connected chat before a test. */
export function resetMainScreenMocks(): void {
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
  snapshot = { ...EMPTY_CHAT, connected: true };
  mockController.newChat.mockImplementation((workspaceId: string) => {
    snapshot = {
      ...snapshot,
      workspaceId,
      activeSessionId: null,
      activeSession: null,
      busy: false,
    };
    listeners.forEach((listener) => {
      listener();
    });
    return Promise.resolve();
  });
  mockController.send.mockResolvedValue(buildHarnessSession());
  mockController.edit.mockResolvedValue(buildHarnessSession());
}

/** One typed client per mock set: the screen keys its effects on the client. */
const builtClients = new WeakMap<
  ReturnType<typeof mockClient>,
  OpenCuriaClient
>();

function typedClient(client: ReturnType<typeof mockClient>): OpenCuriaClient {
  const built = builtClients.get(client) ?? buildClient(client);
  builtClients.set(client, built);
  return built;
}

export function sessionValue(
  client: ReturnType<typeof mockClient>,
): ReturnType<typeof useSession> {
  return buildSessionValue({
    session: {
      serverUrl: "https://curia.example",
      accessToken: "a",
      refreshToken: "r",
      organizationId: "org-a",
    },
    client: typedClient(client),
    user: {
      id: 1,
      email: "user@example.test",
      first_name: "User",
      last_name: "",
      is_instance_admin: false,
      has_password: true,
      organizations: [],
    },
  });
}
