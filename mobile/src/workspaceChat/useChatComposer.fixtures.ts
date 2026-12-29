/** The composer of a chat without its screen (Jest). */
import { renderHook } from "@testing-library/react-native";
import {
  buildHarnessSession,
  buildScheduledMessage,
} from "@opencuria/chat-core/harness.fixtures";
import type {
  HarnessMessage,
  HarnessSteer,
} from "@opencuria/chat-core/harness";
import { buildScheduledTask } from "@opencuria/chat-core/scheduledTasks.fixtures";
import { buildWorkspace } from "@opencuria/client/types/workspaces.fixtures";
import type { ComposerAttachment } from "../platform/pickers";
import {
  EMPTY_CHAT,
  type ChatControllerSnapshot,
} from "../state/chat/chatSnapshot";
import { chatSource } from "../state/chat/chatSource.fixtures";
import { ChatDraftStore } from "../state/chatDrafts";
import { ChatNavigator } from "./chatNavigator";
import { useChatComposer, type ComposerInput } from "./useChatComposer";

export function buildSteer(
  overrides: Partial<HarnessSteer> = {},
): HarnessSteer {
  return {
    id: "q1",
    content: "",
    skill_ids: [],
    client_message_ids: [],
    created_at: "2026-12-08T08:00:00Z",
    ...overrides,
  };
}

export function controller() {
  return {
    getSnapshot: jest.fn(() => EMPTY_CHAT),
    previewPrompt: jest.fn(() => jest.fn()),
    steer: jest.fn(() => Promise.resolve()),
    send: jest.fn(() => Promise.resolve(buildHarnessSession())),
    edit: jest.fn(() => Promise.resolve(buildHarnessSession())),
    schedule: jest.fn(() => Promise.resolve(buildScheduledMessage())),
    scheduleChat: jest.fn(() => Promise.resolve(buildScheduledTask())),
    withdrawSteer: jest.fn(() => Promise.resolve()),
    sendScheduledNow: jest.fn(() => Promise.resolve()),
    reschedule: jest.fn(() => Promise.resolve()),
    withdrawScheduled: jest.fn(() => Promise.resolve()),
    deleteScheduled: jest.fn(() => Promise.resolve()),
    dismissNotice: jest.fn(() => Promise.resolve()),
  };
}

export type FindResult = Awaited<
  ReturnType<NonNullable<ComposerInput["client"]>["files"]["findFiles"]>
>;

/** A file search answer for workspace w1. */
export function found(paths: string[], error?: string): FindResult {
  return {
    workspace_id: "w1",
    request_id: "r1",
    query: "",
    paths,
    truncated: false,
    ...(error ? { error } : {}),
  };
}

export function client(
  findFiles = jest.fn<Promise<FindResult>, [string, string]>(() =>
    Promise.resolve(found(["/workspace/src/app.ts", "/tmp/app.log"])),
  ),
) {
  return {
    files: { uploadWith: jest.fn(), findFiles },
  };
}

/** The chat on screen and where its messages come from. */
export function open(change: Partial<ChatControllerSnapshot> = {}) {
  const transcript = chatSource({ activeSessionId: "s1", ...change });
  return { chat: transcript.getSnapshot(), transcript };
}

/** The composer of a chat, with its draft and skills kept in plain state. */
export function composer(change: Partial<ComposerInput> = {}) {
  const navigator = new ChatNavigator();
  navigator.request({ workspaceId: "w1" });
  const state = {
    draft: "",
    skills: [] as string[],
    files: [] as ComposerAttachment[],
  };
  const input: ComposerInput = {
    client: client(),
    controller: controller(),
    ...open(),
    offline: false,
    workspace: buildWorkspace({ id: "w1" }),
    navigationReady: true,
    ready: true,
    activeIsSubtask: false,
    chatUnavailable: false,
    harness: "native",
    mode: "build",
    model: "smart",
    effort: "",
    outbox: new ChatDraftStore(null).outbox,
    setDraft: jest.fn((update: string | ((current: string) => string)) => {
      state.draft = typeof update === "function" ? update(state.draft) : update;
    }),
    followDraft: jest.fn(() => jest.fn()),
    setAttachments: jest.fn((update) => {
      state.files = typeof update === "function" ? update(state.files) : update;
    }),
    setMode: jest.fn(),
    rememberModel: jest.fn(),
    navigator,
    loadOverview: jest.fn(() => Promise.resolve()),
    setError: jest.fn(),
    onScheduledTask: jest.fn(),
    setSkillIds: jest.fn((update) => {
      state.skills =
        typeof update === "function" ? update(state.skills) : update;
    }),
    ...change,
  };
  let rendered = 0;
  const hook = renderHook(
    (props: ComposerInput) => {
      rendered += 1;
      return useChatComposer(props);
    },
    { initialProps: input },
  );
  return {
    hook,
    renders: () => rendered,
    input,
    state,
    rerender: (next: Partial<ComposerInput>) => {
      hook.rerender({ ...input, ...next });
    },
  };
}

export function message(
  id: string,
  role: "user" | "assistant",
  content: string,
): HarnessMessage {
  return {
    id,
    session_id: "s1",
    role,
    content,
    parts: [],
    created_at: "2026-12-08T08:00:00Z",
  };
}

export function prompt(
  id: string,
  text: string,
  clientKey?: string,
): HarnessMessage {
  return {
    ...message(id, "user", text),
    session_id: "s1",
    ...(clientKey ? { client_key: clientKey } : {}),
  };
}
