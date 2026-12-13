/**
 * Stand-ins for the app companion's tests (AppCompanionScreen,
 * CompanionWorkspace): the native companion module, the session, the
 * workspace chat, the running recording and the app surface. Tests install
 * them with `jest.mock(path, () => jest.requireActual<Fixtures>(...).xModule())`.
 */
import { Text, View } from "react-native";
import type * as CompanionNative from "../apps/companion/companionNative";

/** The native companion module's calls, recorded. */
export const mockNative = {
  companionReady: jest.fn<undefined, []>(),
  setCompanionTouchMode: jest.fn<
    undefined,
    Parameters<typeof CompanionNative.setCompanionTouchMode>
  >(),
  reloadOpenApp: jest.fn(() => Promise.resolve()),
  closeOpenAppFromCompanion: jest.fn(() => Promise.resolve()),
  menuTriggers: jest.fn(() =>
    Promise.resolve({ shake: true, threeFingerPress: true, button: true }),
  ),
  setMenuTrigger: jest.fn<
    ReturnType<typeof CompanionNative.setMenuTrigger>,
    Parameters<typeof CompanionNative.setMenuTrigger>
  >(() =>
    Promise.resolve({ shake: false, threeFingerPress: true, button: true }),
  ),
  openListeners: new Set<() => void>(),
};

/** `apps/companion/companionNative` over `mockNative`. */
export function companionNativeModule() {
  return {
    DEFAULT_MENU_TRIGGERS: {
      shake: true,
      threeFingerPress: true,
      button: true,
    },
    companionReady: () => {
      mockNative.companionReady();
    },
    setCompanionTouchMode: (
      ...args: Parameters<typeof CompanionNative.setCompanionTouchMode>
    ) => {
      mockNative.setCompanionTouchMode(...args);
    },
    reloadOpenApp: () => mockNative.reloadOpenApp(),
    closeOpenAppFromCompanion: () => mockNative.closeOpenAppFromCompanion(),
    menuTriggers: () => mockNative.menuTriggers(),
    setMenuTrigger: (
      ...args: Parameters<typeof CompanionNative.setMenuTrigger>
    ) => mockNative.setMenuTrigger(...args),
    onCompanionOpen: (listener: () => void) => {
      mockNative.openListeners.add(listener);
      return { remove: () => mockNative.openListeners.delete(listener) };
    },
  };
}

/** The account apps record for the signed-in user of `mockSession`. */
export const ACCOUNT = "https://curia.test/api/v1|org-a|7";

export const mockSession = {
  client: {
    api: { baseUrl: "https://curia.test/api/v1" },
    apps: { get: jest.fn() },
  },
  session: { organizationId: "org-a" },
  user: { id: 7 },
  offline: false,
  booting: false,
  reconnecting: false,
  retry: jest.fn(),
};

/** `state/session/SessionContext` over `mockSession`. */
export function sessionModule() {
  return { useSession: () => mockSession };
}

/** An older chat of the app's workspace. */
export const olderChat = {
  session_id: "chat-1",
  workspace_id: "ws-1",
  workspace_name: "Demo",
  title: "Older chat",
  status: "idle",
  mode: "build",
  agent_name: "build",
  model: "m",
  unread: false,
  updated_at: "2026-11-24T10:00:00Z",
  last_message_at: "2026-11-24T10:00:00Z",
};

/** A row of the chat list. */
type Conversation = typeof olderChat;

/** The chat the companion had open last. */
export const buttonChat = {
  session_id: "chat-2",
  workspace_id: "ws-1",
  workspace_name: "Demo",
  title: "Make the button green",
  status: "idle",
  mode: "build",
  agent_name: "build",
  model: "m",
  unread: false,
  updated_at: "2026-11-24T11:00:00Z",
  last_message_at: "2026-11-24T11:00:00Z",
};

/** A chat of another workspace. */
export const otherChat = {
  session_id: "chat-9",
  workspace_id: "ws-other",
  workspace_name: "Other",
  title: "Another workspace",
  status: "idle",
  mode: "build",
  agent_name: "build",
  model: "m",
  unread: false,
  updated_at: "2026-11-24T12:00:00Z",
  last_message_at: "2026-11-24T12:00:00Z",
};

/** The workspace's chats, plus one of another workspace. */
export const conversations: Conversation[] = [olderChat, buttonChat, otherChat];

/** What the companion reads of its workspace chat. */
interface CompanionChat {
  client: { apps: { get: jest.Mock } };
  offline: boolean;
  chat: {
    activeSessionId: string | null;
    activeSession: { id: string; title: string } | null;
  };
  conversations: Conversation[];
  activeConversation: Conversation | null;
  workspace: { id: string; name: string };
  draftScope: object | null;
  navigationReady: boolean;
  loading: boolean;
  ready: boolean;
  isTransitioning: boolean;
  actionBusy: boolean;
  voice: { record: jest.Mock<Promise<boolean>, []> } | undefined;
  newChat: jest.Mock;
  openConversation: jest.Mock;
  rename: jest.Mock;
  confirmDelete: jest.Mock;
  markConversation: jest.Mock;
}

/** The workspace chat (`useWorkspaceChat`) of chat-2, ready and online. */
export function companionChat(): CompanionChat {
  return {
    client: { apps: { get: jest.fn() } },
    offline: false,
    chat: {
      activeSessionId: "chat-2",
      activeSession: { id: "chat-2", title: "Make the button green" },
    },
    conversations,
    activeConversation: buttonChat,
    workspace: { id: "ws-1", name: "Demo" },
    draftScope: {
      workspaceId: "ws-1",
      sessionId: "chat-2",
      harnessId: "native",
    },
    navigationReady: true,
    loading: false,
    ready: true,
    isTransitioning: false,
    actionBusy: false,
    voice: { record: jest.fn(() => Promise.resolve(true)) },
    newChat: jest.fn(),
    openConversation: jest.fn(),
    rename: jest.fn(),
    confirmDelete: jest.fn(),
    markConversation: jest.fn(),
  };
}

/** The chat `useWorkspaceChat` returns, and the options it was called with. */
export const mockChat: { current: CompanionChat; options: unknown[] } = {
  current: companionChat(),
  options: [],
};

/** `workspaceChat/useWorkspaceChat` over `mockChat`. */
export function workspaceChatModule() {
  return {
    useWorkspaceChat: (options: unknown) => {
      mockChat.options.push(options);
      return mockChat.current;
    },
  };
}

/** The props the chat view got, recorded. */
export const mockChatView = jest.fn<undefined, [Record<string, unknown>]>();

/** `workspaceChat/WorkspaceChatView`: the chat page shows "chat", the sheets "sheets". */
export function workspaceChatViewModule() {
  return {
    WorkspaceChatView: (props: Record<string, unknown>) => {
      mockChatView(props);
      return (
        <Text testID="workspace-chat">
          {props["sheets"] === false ? "chat" : "sheets"}
        </Text>
      );
    },
    WorkspaceChatSheets: () => <View testID="workspace-chat-sheets" />,
  };
}

const quiet = { elapsedMs: 0, levels: [] };
const meter = { subscribe: () => () => undefined, getSnapshot: () => quiet };

/** A recording over the app, in Use mode. */
export const RECORDING = {
  id: "rec-1",
  key: "ws-1|chat-2|native",
  phase: "recording",
  mode: "use",
  surface: { kind: "app", pointable: true },
};

/** The one running recording (`voice/voiceRecording`), null while none. */
export const mockRecording: {
  state: typeof RECORDING | null;
  finish: jest.Mock<undefined, [boolean]>;
  cancel: jest.Mock<undefined, []>;
  setMode: jest.Mock<undefined, [string]>;
} = {
  state: null,
  finish: jest.fn<undefined, [boolean]>(),
  cancel: jest.fn<undefined, []>(),
  setMode: jest.fn<undefined, [string]>(),
};

/** `voice/voiceRecording` over `mockRecording`. */
export function voiceRecordingModule() {
  return {
    useActiveRecording: () => mockRecording.state,
    activeRecording: () =>
      mockRecording.state ? { id: mockRecording.state.id, meter } : null,
    finishRecording: (send: boolean) => {
      mockRecording.finish(send);
    },
    cancelRecording: () => {
      mockRecording.cancel();
    },
    setRecordingMode: (mode: string) => {
      mockRecording.setMode(mode);
    },
  };
}

/** What `useAppSurface` was asked to show, recorded. */
export const mockAppSurface = jest.fn<undefined, [boolean, unknown]>();

/** `apps/companion/useAppSurface` over `mockAppSurface`. */
export function appSurfaceModule() {
  return {
    useAppSurface: (shown: boolean, app: unknown) => {
      mockAppSurface(shown, app);
    },
  };
}

/** Resets the stand-ins between tests. */
export function resetCompanionMocks(): void {
  jest.clearAllMocks();
  mockChat.current = companionChat();
  mockChat.options.length = 0;
  mockRecording.state = null;
}
