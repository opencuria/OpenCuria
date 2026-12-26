import { Text, View } from "react-native";
import { act, fireEvent, render, screen } from "@testing-library/react-native";
import { buildProviderModel } from "@opencuria/chat-core/harnessModels.fixtures";
import type {
  HarnessPart,
  HarnessPermissionRequest,
  HarnessQuestionRequest,
  HarnessSteer,
} from "@opencuria/chat-core/harness";
import { buildWorkspace } from "@opencuria/client/types/workspaces.fixtures";
import type { ChatComposerProps } from "../components/composer/ChatComposer.types";
import type { ChatMessagesProps } from "../components/messages/ChatMessages";
import type { ModelSheetProps } from "../components/ModelSheet";
import { EMPTY_CHAT } from "../state/chat/chatSnapshot";
import { chatSource } from "../state/chat/chatSource.fixtures";
import type { FileViewerSheetProps } from "../tools/files/FileViewerSheet";
import type { NativeModalProps } from "../ui/NativeModal";
import { prop } from "../ui/testing.fixtures";
import { ThemeProvider } from "../ui/theme";
import { buildEngine, buildSkill } from "./workspaceChat.fixtures";
import {
  WorkspaceChatView,
  type WorkspaceChatViewProps,
} from "./WorkspaceChatView";

type WorkspaceChatViewState = WorkspaceChatViewProps["chat"];

// The view wires the chat state into its parts; the parts have their own tests.
const mockParts: {
  composer?: ChatComposerProps | undefined;
  transcript?: ChatMessagesProps | undefined;
  modelSheet?: ModelSheetProps | undefined;
  rename?: NativeModalProps | undefined;
  file?: FileViewerSheetProps | undefined;
} = {};
jest.mock("../components/composer/ChatComposer", () => ({
  ChatComposer: (props: ChatComposerProps) => {
    mockParts.composer = props;
    return null;
  },
}));
jest.mock("../components/messages/ChatMessages", () => ({
  ChatMessages: (props: ChatMessagesProps) => {
    mockParts.transcript = props;
    return null;
  },
}));
jest.mock("../components/ChatLayout", () => ({
  ChatLayout: (props: {
    composer: React.ReactNode;
    overlay: React.ReactNode;
    children: React.ReactNode;
  }) => (
    <>
      {props.overlay}
      {props.children}
      {props.composer}
    </>
  ),
}));
jest.mock("../components/ModelSheet", () => ({
  ModelSheet: (props: ModelSheetProps) => {
    mockParts.modelSheet = props;
    return null;
  },
}));
jest.mock("../ui/NativeModal", () => ({
  NativeModal: (props: NativeModalProps) => {
    mockParts.rename = props;
    return null;
  },
}));
jest.mock("../tools/files/FileViewerSheet", () => ({
  FileViewerSheet: (props: FileViewerSheetProps) => {
    mockParts.file = props;
    return null;
  },
}));
jest.mock("../platform/pickers", () => ({
  pickPhoto: jest.fn(() => Promise.resolve([])),
  pickDocuments: jest.fn(() => Promise.resolve([])),
}));
jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

const part: HarnessPart = {
  id: "part",
  session_id: "s1",
  type: "text",
  state: "completed",
  title: "",
  output: "",
};

const queued: HarnessSteer = {
  id: "q1",
  content: "queued one",
  skill_ids: ["sk1"],
  created_at: "2026-12-08T08:00:00Z",
};

function controller() {
  return {
    stop: jest.fn(() => Promise.resolve([queued])),
    dismissError: jest.fn(),
    fork: jest.fn(() => Promise.resolve(null)),
    requestPartDetail: jest.fn(() => Promise.resolve(part)),
    resolveQuestion: jest.fn(() => Promise.resolve()),
    resolvePermission: jest.fn(() => Promise.resolve()),
  };
}

const question: HarnessQuestionRequest = {
  request_id: "q1",
  session_id: "s1",
  workspace_id: "w1",
  questions: [{ question: "Proceed?", options: [{ label: "Yes" }] }],
};
const permission: HarnessPermissionRequest = {
  request_id: "p1",
  session_id: "s1",
  workspace_id: "w1",
  tool: "bash",
  pattern: "ls",
  title: "Run command",
};

/** The chat state of an open, ready chat; each test changes what it checks. */
function state(
  change: Partial<WorkspaceChatViewState> = {},
): WorkspaceChatViewState {
  return {
    controller: controller(),
    client: null,
    offline: false,
    skills: [buildSkill("sk1")],
    mode: "build",
    harness: "native",
    setSkillIds: jest.fn(),
    engines: [buildEngine("native", { name: "OpenCuria" })],
    model: "smart",
    effort: "high",
    chat: { ...EMPTY_CHAT, activeSessionId: "s1", busy: true },
    transcript: chatSource(),
    navigation: null,
    voice: undefined,
    workspaceId: "w1",
    workspace: buildWorkspace({ id: "w1" }),
    navigationReady: true,
    ready: true,
    activeIsSubtask: false,
    chatUnavailable: false,
    draft: "draft text",
    setAttachments: jest.fn(),
    setError: jest.fn(),
    send: jest.fn(() => Promise.resolve()),
    resolving: new Set<string>(),
    gateAction: jest.fn((_id: string, action: () => Promise<void>) => action()),
    activeEdit: null,
    setComposerText: jest.fn(),
    submitEdit: jest.fn(() => Promise.resolve()),
    attachments: [],
    setComposerAttachments: jest.fn(),
    scheduleDraft: jest.fn(() => Promise.resolve()),
    setEditing: jest.fn(),
    steering: false,
    restoreToDraft: jest.fn(),
    missingModel: false,
    skillIds: ["sk1"],
    selectedModel: buildProviderModel({ id: "smart", name: "Smart model" }),
    followsAgentDefault: false,
    openSheet: jest.fn(),
    searchMentions: jest.fn(() => Promise.resolve([])),
    contextKey: "ctx",
    error: null,
    setNoticeInset: jest.fn(),
    offlineNoticeHidden: false,
    setOfflineNoticeHidden: jest.fn(),
    refresh: jest.fn(() => Promise.resolve()),
    loading: false,
    startEdit: jest.fn(),
    openRelatedChat: jest.fn(),
    openFile: jest.fn(),
    resolveMedia: jest.fn(),
    noticeInset: 24,
    sheet: null,
    setSheet: jest.fn(),
    saveRename: jest.fn(() => Promise.resolve()),
    renameText: "Fix tests",
    renaming: false,
    setRenameText: jest.fn(),
    closeSheet: jest.fn(),
    modelsForEngine: [],
    recentModels: [],
    engineOptions: [],
    catalogError: null,
    selectModel: jest.fn(),
    selectEffort: jest.fn(),
    selectAgent: jest.fn(),
    media: null,
    file: null,
    insertIntoChat: jest.fn(),
    closeFile: jest.fn(),
    ...change,
  };
}

function view(
  chat: WorkspaceChatViewState,
  props: Partial<WorkspaceChatViewProps> = {},
) {
  render(
    <ThemeProvider initialMode="dark">
      <WorkspaceChatView chat={chat} scopeKey="w1:s1" {...props} />
    </ThemeProvider>,
  );
}

function composer(): ChatComposerProps {
  if (!mockParts.composer) throw new Error("No composer.");
  return mockParts.composer;
}

function transcript(): ChatMessagesProps {
  if (!mockParts.transcript) throw new Error("No transcript.");
  return mockParts.transcript;
}

beforeEach(() => {
  for (const key of Object.keys(mockParts))
    Reflect.deleteProperty(mockParts, key);
});

describe("WorkspaceChatView: composer", () => {
  it("writes and sends the chat's draft with the run settings", () => {
    const chat = state();
    view(chat);
    expect(composer()).toMatchObject({
      draft: "draft text",
      onSend: chat.send,
      onSchedule: chat.scheduleDraft,
      busy: true,
      steering: false,
      disabled: false,
      canSend: true,
      placeholder: "Ask OpenCuria",
      settings: {
        harness: "OpenCuria",
        mode: "build",
        model: "Smart model",
        effort: "High",
      },
      skills: [{ id: "sk1", name: buildSkill("sk1").name }],
      selectedSkillIds: ["sk1"],
      contextKey: "ctx",
      testID: "chat-composer",
    });
    expect(composer().editing).toBeUndefined();
    composer().onDraftChange("new", { start: 3, end: 3 });
    expect(chat.setComposerText).toHaveBeenCalledWith("new");
    composer().onSettings?.();
    expect(chat.openSheet).toHaveBeenCalledWith("settings");
  });

  it("names the model by id without a catalog entry and leaves out an empty effort", () => {
    view(state({ selectedModel: undefined, effort: "" }));
    expect(composer().settings).toMatchObject({ model: "smart", effort: "" });
  });

  it.each([
    {
      chat: "a chat that follows the agent default",
      change: {
        followsAgentDefault: true,
        model: "",
        selectedModel: undefined,
      },
      model: "Agent default",
      defaultOption: "Agent default",
    },
    {
      chat: "such a chat with a model picked",
      change: { followsAgentDefault: true },
      model: "Smart model",
      defaultOption: "Agent default",
    },
    {
      chat: "a chat without a model that follows nothing",
      change: { model: "", selectedModel: undefined },
      model: "",
      defaultOption: undefined,
    },
  ])(
    "names the agent default for $chat",
    ({ change, model, defaultOption }) => {
      view(state({ ...change, sheet: "settings" }));
      expect(composer().settings).toMatchObject({ model });
      expect(mockParts.modelSheet?.defaultOption).toBe(defaultOption);
    },
  );

  it("edits a sent prompt in place of the draft, never steering or scheduling", () => {
    const chat = state({
      steering: true,
      activeEdit: {
        messageId: "m1",
        bubbleKey: "m1",
        sessionId: "s1",
        text: "old prompt",
        attachments: [],
      },
    });
    view(chat);
    expect(composer()).toMatchObject({
      draft: "old prompt",
      onSend: chat.submitEdit,
      steering: false,
      placeholder: "Ask OpenCuria",
      editing: { id: "m1" },
    });
    expect(composer().onSchedule).toBeUndefined();
    composer().editing?.onCancel();
    expect(chat.setEditing).toHaveBeenCalledWith(null);
  });

  it("hides the edit's cancel while the edit is on its way", () => {
    view(
      state({
        activeEdit: {
          messageId: "m1",
          bubbleKey: "m1",
          sessionId: "s1",
          text: "x",
          attachments: [],
          sending: true,
        },
      }),
    );
    expect(composer().editing).toBeUndefined();
  });

  it("steers a running turn", () => {
    view(state({ steering: true }));
    expect(composer()).toMatchObject({
      steering: true,
      placeholder: "Steer the agent…",
    });
  });

  it("lets a prompt be written but not sent offline, without the run settings", () => {
    view(state({ offline: true, chatUnavailable: true }));
    expect(composer()).toMatchObject({ canSend: false, disabled: false });
    expect(composer().settings).toBeUndefined();
    expect(composer().onSettings).toBeUndefined();
    expect(composer().onSearchMentions).toBeUndefined();
    expect(composer().onSchedule).toBeUndefined();
  });

  it("disables sending while the chat cannot take a message, and is idle before navigation", () => {
    view(state({ chatUnavailable: true, navigationReady: false }));
    expect(composer()).toMatchObject({ disabled: true, busy: false });
  });

  it("gives queued messages back to the draft when stopping", async () => {
    const chat = state();
    view(chat);
    await act(() => composer().onStop?.() ?? Promise.resolve());
    expect(chat.restoreToDraft).toHaveBeenCalledWith([queued]);
    const closed = state({ controller: null });
    view(closed);
    await act(() => composer().onStop?.() ?? Promise.resolve());
    expect(closed.restoreToDraft).toHaveBeenCalledWith([]);
  });

  it("answers questions and permissions through the chat's gate", async () => {
    const chat = state({
      chat: {
        ...EMPTY_CHAT,
        activeSessionId: "s1",
        questions: [question],
        permissions: [permission],
      },
      resolving: new Set(["q1"]),
    });
    view(chat);
    const gates = composer().gates;
    expect(gates).toMatchObject({
      questions: [question],
      permissions: [permission],
      submitting: true,
      resolving: false,
    });
    await act(async () => {
      await gates?.onSubmitQuestion("q1", ["yes"]);
      await gates?.onSkipQuestion("q1");
      await gates?.onResolvePermission("p1", "always");
    });
    expect(chat.gateAction).toHaveBeenCalledTimes(3);
    expect(chat.controller?.resolveQuestion).toHaveBeenCalledWith("q1", [
      "yes",
    ]);
    expect(chat.controller?.resolveQuestion).toHaveBeenCalledWith(
      "q1",
      [],
      true,
    );
    expect(chat.controller?.resolvePermission).toHaveBeenCalledWith(
      "p1",
      "always",
    );
  });

  it("shows no gates before navigation and fails an answer without an open chat", async () => {
    view(
      state({
        navigationReady: false,
        chat: { ...EMPTY_CHAT, questions: [question] },
      }),
    );
    expect(composer().gates).toMatchObject({ questions: [], permissions: [] });
    view(state({ controller: null }));
    await expect(composer().gates?.onSkipQuestion("q1")).rejects.toThrow(
      "No chat is open.",
    );
  });
});

describe("WorkspaceChatView: transcript", () => {
  it("shows the chat's messages with the actions of an open chat", async () => {
    const chat = state({
      navigation: {
        workspaceId: "w1",
        revision: 3,
      },
    });
    view(chat);
    expect(transcript()).toMatchObject({
      loading: false,
      busy: true,
      disabled: false,
      contentInsetTop: 24,
      editingMessageId: null,
      mediaScopeKey: "ctx:false:false",
      onEdit: chat.startEdit,
      onOpenFile: chat.openFile,
      skills: chat.skills,
      testID: "chat-transcript",
    });
    await act(() => transcript().onFork?.("m1") ?? Promise.resolve());
    expect(chat.controller?.fork).toHaveBeenCalledWith("m1");
    expect(chat.setError).toHaveBeenCalledWith(null);
    transcript().onOpenSubtask?.("child");
    expect(chat.setAttachments).toHaveBeenCalledWith([]);
    expect(chat.setSkillIds).toHaveBeenCalledWith([]);
    expect(chat.openRelatedChat).toHaveBeenCalledWith("child");
    await transcript().onRequestPartDetail?.("s1", "part");
    expect(chat.controller?.requestPartDetail).toHaveBeenCalledWith(
      "s1",
      "part",
    );
  });

  it("waits for the chat's navigation unless it failed", () => {
    const stale = {
      id: "m1",
      session_id: "s0",
      role: "user" as const,
      content: "old",
      parts: [],
      created_at: "2026-12-08T08:00:00Z",
    };
    view(
      state({
        navigationReady: false,
        chat: { ...EMPTY_CHAT, busy: true },
        transcript: chatSource({ messages: [stale] }),
      }),
    );
    expect(transcript()).toMatchObject({
      loading: true,
      messages: [],
      busy: false,
    });
    view(state({ navigationReady: false, error: "Server down." }));
    expect(transcript().loading).toBe(false);
    view(
      state({
        navigationReady: false,
        chat: { ...EMPTY_CHAT, error: "Gone." },
      }),
    );
    expect(transcript().loading).toBe(false);
    view(state({ navigationReady: false, workspaceId: null }));
    expect(transcript().loading).toBe(false);
    view(state({ loading: true }));
    expect(transcript().loading).toBe(true);
  });

  it("offers only reading offline and no prompt edits in subtasks", async () => {
    view(state({ offline: true }));
    expect(transcript()).toMatchObject({
      onEdit: undefined,
      onFork: undefined,
      onOpenFile: undefined,
    });
    await expect(transcript().onRequestPartDetail?.("s1", "p")).rejects.toThrow(
      "Details need a connection.",
    );
    view(state({ activeIsSubtask: true, ready: false }));
    expect(transcript()).toMatchObject({ onEdit: undefined, disabled: true });
  });

  it("marks the message being edited", () => {
    view(
      state({
        activeEdit: {
          messageId: "m1",
          bubbleKey: "m1",
          sessionId: "s1",
          text: "x",
          attachments: [],
        },
      }),
    );
    expect(transcript().editingMessageId).toBe("m1");
  });
});

describe("WorkspaceChatView: banners", () => {
  it("shows the offline notice with retry, hides it on dismiss and while reconnecting", () => {
    const onRetry = jest.fn();
    const chat = state({ offline: true });
    view(chat, { onRetryConnection: onRetry, offlineMessage: "Offline." });
    const notice = screen.getByTestId("offline-notice");
    expect(notice).toHaveTextContent("Offline.", { exact: false });
    fireEvent.press(screen.getByText("Retry"));
    expect(onRetry).toHaveBeenCalledTimes(1);
    fireEvent.press(screen.getByLabelText("Dismiss message"));
    expect(chat.setOfflineNoticeHidden).toHaveBeenCalledWith(true);
    view(state({ offline: true }), {
      onRetryConnection: onRetry,
      reconnecting: true,
    });
    expect(screen.queryByText("Retry")).toBeNull();
    view(state({ offline: true, offlineNoticeHidden: true }));
    expect(screen.queryByTestId("offline-notice")).toBeNull();
  });

  it("shows the chat's error with retry and dismisses it in both places", () => {
    const chat = state({ chat: { ...EMPTY_CHAT, error: "Turn failed." } });
    view(chat);
    expect(screen.getByTestId("chat-error")).toHaveTextContent("Turn failed.", {
      exact: false,
    });
    fireEvent.press(screen.getByText("Retry"));
    expect(chat.refresh).toHaveBeenCalledTimes(1);
    fireEvent.press(screen.getByLabelText("Dismiss message"));
    expect(chat.setError).toHaveBeenCalledWith(null);
    expect(chat.controller?.dismissError).toHaveBeenCalledTimes(1);
    view(
      state({
        error: "Load failed.",
        chat: { ...EMPTY_CHAT, error: "Turn failed." },
      }),
    );
    expect(screen.getByTestId("chat-error")).toHaveTextContent("Load failed.", {
      exact: false,
    });
  });

  it("adds the host's notices and reports the banners' height to pad the transcript", () => {
    const chat = state();
    view(chat, { notices: <Text>Companion notice</Text> });
    expect(screen.getByText("Companion notice")).toBeTruthy();
    expect(screen.queryByTestId("chat-error")).toBeNull();
    const overlay = screen.UNSAFE_root.findAll(
      (node) =>
        node.type === View && typeof prop(node, "onLayout") === "function",
    )[0];
    if (!overlay) throw new Error("No overlay.");
    fireEvent(overlay, "layout", { nativeEvent: { layout: { height: 58 } } });
    expect(chat.setNoticeInset).toHaveBeenCalledWith(58);
  });
});

describe("WorkspaceChatView: sheets", () => {
  it("renames the chat in its sheet", () => {
    const chat = state({ sheet: "rename" });
    view(chat);
    expect(mockParts.rename).toMatchObject({
      visible: true,
      title: "Rename conversation",
      primaryAction: { title: "Save", disabled: false, busy: false },
    });
    mockParts.rename?.primaryAction?.onPress();
    expect(chat.saveRename).toHaveBeenCalledTimes(1);
    mockParts.rename?.onClose();
    expect(chat.setSheet).toHaveBeenCalledWith(null);
  });

  it("refuses an empty name and shows the save on its way", () => {
    view(state({ sheet: "rename", renameText: "  ", renaming: true }));
    expect(mockParts.rename).toMatchObject({
      primaryAction: { disabled: true, busy: true },
    });
  });

  it("chooses the model in its sheet and links to the providers", () => {
    const onOpenSettings = jest.fn();
    const chat = state({ sheet: "settings" });
    view(chat, { onOpenSettings });
    expect(mockParts.modelSheet).toMatchObject({
      visible: true,
      model: "smart",
      effort: "high",
      engine: "native",
      unavailableMessage:
        "OpenCuria models unavailable. Check the provider account in Settings.",
    });
    mockParts.modelSheet?.onUnavailablePress?.();
    expect(onOpenSettings).toHaveBeenCalledWith(["providers"]);
    mockParts.modelSheet?.onClose();
    expect(chat.closeSheet).toHaveBeenCalledWith("settings");
    view(state({ catalogError: "Catalog failed." }));
    expect(mockParts.modelSheet).toMatchObject({
      visible: false,
      unavailableMessage: "Catalog failed.",
    });
    expect(mockParts.modelSheet?.onUnavailablePress).toBeUndefined();
  });

  it("opens the file viewer only for a workspace with a client", () => {
    view(state({ sheet: "file", file: "/workspace/a.ts" }));
    expect(mockParts.file).toBeUndefined();
  });

  it("leaves the sheets to the host when asked", () => {
    view(state({ sheet: "rename" }), { sheets: false });
    expect(mockParts.rename).toBeUndefined();
    expect(mockParts.modelSheet).toBeUndefined();
  });
});
