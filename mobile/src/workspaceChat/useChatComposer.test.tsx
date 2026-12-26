import { act, renderHook } from "@testing-library/react-native";
import {
  buildHarnessSession,
  buildScheduledMessage,
} from "@opencuria/chat-core/harness.fixtures";
import type {
  HarnessMessage,
  HarnessSteer,
} from "@opencuria/chat-core/harness";
import { filterMentionCandidates } from "@opencuria/chat-core/harnessMentions";
import { buildWorkspace } from "@opencuria/client/types/workspaces.fixtures";
import {
  EMPTY_CHAT,
  type ChatControllerSnapshot,
} from "../state/chat/chatSnapshot";
import { chatSource } from "../state/chat/chatSource.fixtures";
import { showToast } from "../ui/toast";
import { ChatNavigator } from "./chatNavigator";
import {
  finishPromptEdit,
  scheduleSubmission,
  sendSubmission,
  submitPromptEdit,
} from "./composerSubmit";
import { useChatComposer, type ComposerInput } from "./useChatComposer";

// Submitting itself is composerSubmit's (composerSubmit.test.ts); this hook
// decides what is submitted, when, and what the composer shows meanwhile.
jest.mock("./composerSubmit", () => ({
  sendSubmission: jest.fn(() => Promise.resolve()),
  scheduleSubmission: jest.fn(() => Promise.resolve()),
  submitPromptEdit: jest.fn((_context: unknown, target: unknown) =>
    Promise.resolve(target),
  ),
  finishPromptEdit: jest.fn(() => Promise.resolve()),
}));
jest.mock("../ui/toast", () => ({ showToast: jest.fn() }));

const submission = { text: "hello", skillIds: [], attachments: [] };

function buildSteer(overrides: Partial<HarnessSteer> = {}): HarnessSteer {
  return {
    id: "q1",
    content: "",
    skill_ids: [],
    created_at: "2026-12-08T08:00:00Z",
    ...overrides,
  };
}

function controller() {
  return {
    getSnapshot: jest.fn(() => EMPTY_CHAT),
    previewPrompt: jest.fn(() => jest.fn()),
    steer: jest.fn(() => Promise.resolve()),
    send: jest.fn(() => Promise.resolve(buildHarnessSession())),
    edit: jest.fn(() => Promise.resolve(buildHarnessSession())),
    schedule: jest.fn(() => Promise.resolve(buildScheduledMessage())),
    withdrawSteer: jest.fn(() =>
      Promise.resolve(
        buildSteer({ content: "queued text", skill_ids: ["s2"] }),
      ),
    ),
    sendScheduledNow: jest.fn(() => Promise.resolve()),
    reschedule: jest.fn(() => Promise.resolve()),
    withdrawScheduled: jest.fn(() =>
      Promise.resolve(
        buildScheduledMessage({ content: "later", skill_ids: ["s2"] }),
      ),
    ),
    dismissNotice: jest.fn(() => Promise.resolve()),
  };
}

type FindResult = Awaited<
  ReturnType<NonNullable<ComposerInput["client"]>["files"]["findFiles"]>
>;

/** A file search answer for workspace w1. */
function found(paths: string[], error?: string): FindResult {
  return {
    workspace_id: "w1",
    request_id: "r1",
    query: "",
    paths,
    truncated: false,
    ...(error ? { error } : {}),
  };
}

function client(
  findFiles = jest.fn<Promise<FindResult>, [string, string]>(() =>
    Promise.resolve(found(["/workspace/src/app.ts", "/tmp/app.log"])),
  ),
) {
  return {
    files: { createUpload: jest.fn(), forget: jest.fn(), findFiles },
    scheduledTasks: { create: jest.fn() },
  };
}

/** The chat on screen and where its messages come from. */
function open(change: Partial<ChatControllerSnapshot> = {}) {
  const transcript = chatSource({ activeSessionId: "s1", ...change });
  return { chat: transcript.getSnapshot(), transcript };
}

/** The composer of a chat, with its draft and skills kept in plain state. */
function composer(change: Partial<ComposerInput> = {}) {
  const navigator = new ChatNavigator();
  navigator.request({ workspaceId: "w1" });
  const state = { draft: "", skills: [] as string[] };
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
    draft: "",
    setDraft: jest.fn((update: string | ((current: string) => string)) => {
      state.draft = typeof update === "function" ? update(state.draft) : update;
    }),
    followDraft: jest.fn(() => jest.fn()),
    setAttachments: jest.fn(),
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

function message(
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

function prompt(id: string, text: string, clientKey?: string): HarnessMessage {
  return {
    ...message(id, "user", text),
    session_id: "s1",
    ...(clientKey ? { client_key: clientKey } : {}),
  };
}

beforeEach(() => jest.clearAllMocks());

describe("useChatComposer: sending", () => {
  it("sends with the chat on screen as the context", async () => {
    const { hook } = composer();
    await act(() => hook.result.current.send(submission));
    expect(sendSubmission).toHaveBeenCalledWith(
      expect.objectContaining({ activeSessionId: "s1", model: "smart" }),
      submission,
    );
  });

  it("sends one submission at a time and accepts the next after it", async () => {
    let finish: () => void = () => undefined;
    jest.mocked(sendSubmission).mockImplementationOnce(
      () =>
        new Promise<void>((resolve) => {
          finish = resolve;
        }),
    );
    const { hook } = composer();
    let first: Promise<void> | undefined;
    act(() => {
      first = hook.result.current.send(submission);
      void hook.result.current.send(submission);
    });
    expect(sendSubmission).toHaveBeenCalledTimes(1);
    await act(async () => {
      finish();
      await first;
    });
    await act(() => hook.result.current.send(submission));
    expect(sendSubmission).toHaveBeenCalledTimes(2);
  });

  it("accepts the next submission after a failed one", async () => {
    jest.mocked(sendSubmission).mockRejectedValueOnce(new Error("offline"));
    const { hook } = composer();
    await act(async () => {
      await expect(hook.result.current.send(submission)).rejects.toThrow(
        "offline",
      );
    });
    await act(() => hook.result.current.send(submission));
    expect(sendSubmission).toHaveBeenCalledTimes(2);
  });

  it("schedules a draft with the chat on screen", async () => {
    const { hook } = composer();
    const at = new Date("2026-12-09T09:00:00Z");
    await act(() => hook.result.current.scheduleDraft(submission, at));
    expect(scheduleSubmission).toHaveBeenCalledWith(
      expect.objectContaining({ activeSessionId: "s1" }),
      submission,
      at,
    );
  });
});

describe("useChatComposer: editing a sent prompt", () => {
  it("moves the prompt into the composer and types into it instead of the draft", () => {
    const sent = prompt("m1", "fix it", "local-1");
    const { hook, input, rerender } = composer({
      ...open({ messages: [sent] }),
    });
    act(() => {
      hook.result.current.startEdit(sent);
    });
    expect(hook.result.current.activeEdit).toMatchObject({
      messageId: "m1",
      bubbleKey: "local-1",
      sessionId: "s1",
      text: "fix it",
      attachments: [],
    });
    const appendPlease = (text: string) => `${text} please`;
    act(() => {
      hook.result.current.setComposerText(appendPlease);
    });
    act(() => {
      hook.result.current.setComposerAttachments([
        { id: "a", uri: "file:///a", name: "a" },
      ]);
    });
    expect(hook.result.current.activeEdit).toMatchObject({
      text: "fix it please",
      attachments: [{ id: "a" }],
    });
    expect(input.setDraft).not.toHaveBeenCalled();
    expect(input.setAttachments).not.toHaveBeenCalled();
    rerender(open({ messages: [sent] }));
    expect(hook.result.current.activeEdit).not.toBeNull();
  });

  it("types into the chat's draft without an edit", () => {
    const { hook, input, state } = composer();
    act(() => {
      hook.result.current.setComposerText("draft");
    });
    act(() => {
      hook.result.current.setComposerAttachments([]);
    });
    expect(state.draft).toBe("draft");
    expect(input.setAttachments).toHaveBeenCalledWith([]);
  });

  it("starts no edit without a chat on screen", () => {
    const sent = prompt("m1", "x");
    const { hook } = composer({
      ...open({ activeSessionId: null, messages: [sent] }),
    });
    act(() => {
      hook.result.current.startEdit(sent);
    });
    expect(hook.result.current.activeEdit).toBeNull();
  });

  it("ends the edit in another chat, offline or once its bubble is gone", () => {
    const sent = prompt("m1", "fix it");
    const other = composer(open({ messages: [sent] }));
    act(() => {
      other.hook.result.current.startEdit(sent);
    });
    other.rerender(open({ activeSessionId: "s2", messages: [sent] }));
    expect(other.hook.result.current.activeEdit).toBeNull();
    other.rerender(open({ messages: [sent] }));
    expect(other.hook.result.current.activeEdit).toBeNull();

    const offline = composer(open({ messages: [sent] }));
    act(() => {
      offline.hook.result.current.startEdit(sent);
    });
    offline.rerender({ ...open({ messages: [sent] }), offline: true });
    expect(offline.hook.result.current.activeEdit).toBeNull();

    const gone = composer(open({ messages: [sent] }));
    act(() => {
      gone.hook.result.current.startEdit(sent);
    });
    gone.rerender(open({ messages: [] }));
    expect(gone.hook.result.current.activeEdit).toBeNull();
  });

  it("ends the edit when its bubble's key changes", () => {
    const sent = prompt("m1", "fix it", "local-1");
    const { hook, rerender } = composer(open({ messages: [sent] }));
    act(() => {
      hook.result.current.startEdit(sent);
    });
    rerender({
      ...open({ messages: [{ ...sent, client_key: "local-2" }] }),
    });
    expect(hook.result.current.activeEdit).toBeNull();
  });

  it("keeps the edit while the chat is still loading its messages", () => {
    const sent = prompt("m1", "fix it");
    const { hook, rerender } = composer(open({ messages: [sent] }));
    act(() => {
      hook.result.current.startEdit(sent);
    });
    rerender({ ...open({ messages: [] }), navigationReady: false });
    expect(hook.result.current.activeEdit).toMatchObject({ messageId: "m1" });
  });

  it("sends the edit, marks it sending, then ends it and finishes the restart", async () => {
    const sent = prompt("m1", "fix it");
    let release: () => void = () => undefined;
    jest.mocked(submitPromptEdit).mockImplementationOnce(
      (_context, target) =>
        new Promise((resolve) => {
          release = () => {
            if (target) resolve(target);
          };
        }),
    );
    const { hook } = composer(open({ messages: [sent] }));
    act(() => {
      hook.result.current.startEdit(sent);
    });
    let done: Promise<void> | undefined;
    act(() => {
      done = hook.result.current.submitEdit({ ...submission, text: "fix all" });
    });
    expect(hook.result.current.activeEdit).toMatchObject({ sending: true });
    expect(submitPromptEdit).toHaveBeenCalledWith(
      expect.objectContaining({ activeSessionId: "s1" }),
      expect.objectContaining({ messageId: "m1" }),
      { ...submission, text: "fix all" },
    );
    await act(async () => {
      release();
      await done;
    });
    expect(hook.result.current.activeEdit).toBeNull();
    expect(finishPromptEdit).toHaveBeenCalledTimes(1);
  });

  it("gives a failed edit back for editing and passes the error on", async () => {
    const sent = prompt("m1", "fix it");
    jest.mocked(submitPromptEdit).mockRejectedValueOnce(new Error("conflict"));
    const { hook } = composer(open({ messages: [sent] }));
    act(() => {
      hook.result.current.startEdit(sent);
    });
    await act(async () => {
      await expect(hook.result.current.submitEdit(submission)).rejects.toThrow(
        "conflict",
      );
    });
    expect(hook.result.current.activeEdit).toMatchObject({
      messageId: "m1",
      sending: false,
    });
    expect(finishPromptEdit).not.toHaveBeenCalled();
  });
});

describe("useChatComposer: mentions", () => {
  it("searches the workspace's files and keeps only workspace paths", async () => {
    const { hook, input } = composer();
    const found = await act(() => hook.result.current.searchMentions("app"));
    expect(input.client?.files.findFiles).toHaveBeenCalledWith("w1", "app");
    expect(found.map((candidate) => candidate.label)).toEqual(["src/app.ts"]);
    expect(JSON.stringify(found)).not.toContain("app.log");
  });

  it("does not search files for agent mentions, offline clients or without a workspace", async () => {
    const findFiles = jest.fn<Promise<FindResult>, [string, string]>(() =>
      Promise.resolve(found([])),
    );
    const { hook } = composer({ client: client(findFiles) });
    await act(() => hook.result.current.searchMentions("agent:ex"));
    expect(findFiles).not.toHaveBeenCalled();
    const offline = composer({ client: null });
    await act(() => offline.hook.result.current.searchMentions("app"));
    const navigator = new ChatNavigator();
    const none = composer({ client: client(findFiles), navigator });
    await act(() => none.hook.result.current.searchMentions("app"));
    expect(findFiles).not.toHaveBeenCalled();
  });

  it("drops a search a newer one overtook and treats a failed search as no files", async () => {
    let answer: (value: FindResult) => void = () => undefined;
    const findFiles = jest
      .fn<Promise<FindResult>, [string, string]>()
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            answer = resolve;
          }),
      )
      .mockRejectedValueOnce(new Error("down"));
    const { hook } = composer({ client: client(findFiles) });
    let older: Promise<unknown> | undefined;
    act(() => {
      older = hook.result.current.searchMentions("app");
    });
    // A failed search still offers the agents (no files).
    const newer = await act(() => hook.result.current.searchMentions(""));
    answer(found(["/workspace/app.ts"]));
    await expect(older).resolves.toEqual([]);
    expect(newer).toEqual(filterMentionCandidates("", []));
    expect(newer).not.toHaveLength(0);
  });

  it("drops results of a search whose workspace changed meanwhile, and errors reported by the server", async () => {
    const navigator = new ChatNavigator();
    navigator.request({ workspaceId: "w1" });
    let answer: (value: FindResult) => void = () => undefined;
    const findFiles = jest
      .fn<Promise<FindResult>, [string, string]>()
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            answer = resolve;
          }),
      )
      .mockResolvedValueOnce(found(["/workspace/app.ts"], "too many"));
    const { hook } = composer({ client: client(findFiles), navigator });
    let pending: Promise<unknown> | undefined;
    act(() => {
      pending = hook.result.current.searchMentions("app");
    });
    navigator.request({ workspaceId: "w2" });
    answer(found(["/workspace/app.ts"]));
    await expect(pending).resolves.toEqual([]);
    const reported = await act(() => hook.result.current.searchMentions("app"));
    expect(JSON.stringify(reported)).not.toContain("/workspace/");
  });
});

describe("useChatComposer: queue and notice", () => {
  it("offers the outgoing queue and the run notice once the chat is shown", () => {
    const steer = buildSteer({ content: "also this" });
    const failed: HarnessMessage = {
      ...message("a1", "assistant", ""),
      session_id: "s1",
      error: "model overloaded",
    };
    const { hook, input } = composer({
      ...open({
        messages: [failed],
        steers: [steer],
      }),
    });
    expect(hook.result.current.outgoing).toMatchObject({
      steers: [steer],
      canSendNow: true,
    });
    expect(hook.result.current.notice?.notice).toMatchObject({
      messageId: "a1",
      text: "model overloaded",
      tone: "error",
    });
    const dismiss = hook.result.current.notice?.onDismiss;
    act(() => {
      void dismiss?.("a1");
    });
    expect(input.controller?.dismissNotice).toHaveBeenCalledWith("a1");
  });

  it("follows the run notice and stays as it is while a reply streams", () => {
    const reply = message("a1", "assistant", "On it");
    const chat = open({ messages: [reply] });
    const { hook, renders } = composer(chat);
    const before = renders();
    act(() => {
      chat.transcript.publish({ messages: [{ ...reply, content: "On it." }] });
    });
    expect(renders()).toBe(before);
    const failed = { ...reply, error: "model overloaded" };
    act(() => {
      chat.transcript.publish({ messages: [failed] });
    });
    const shown = hook.result.current.notice?.notice;
    expect(shown).toMatchObject({ messageId: "a1", text: "model overloaded" });
    act(() => {
      chat.transcript.publish({ messages: [{ ...failed, content: "" }] });
    });
    expect(hook.result.current.notice?.notice).toBe(shown);
    act(() => {
      chat.transcript.publish({ messages: [prompt("m2", "again")] });
    });
    expect(hook.result.current.notice?.notice).toBeNull();
  });

  it("offers no queue or notice offline, before the chat is shown or without a controller", () => {
    expect(
      composer({ offline: true }).hook.result.current.outgoing,
    ).toBeUndefined();
    expect(
      composer({ navigationReady: false }).hook.result.current.notice,
    ).toBeUndefined();
    expect(
      composer({ controller: null }).hook.result.current.outgoing,
    ).toBeUndefined();
    expect(
      composer({ chatUnavailable: true }).hook.result.current.outgoing,
    ).toMatchObject({
      canSendNow: false,
    });
  });

  it("puts a withdrawn steer back below what the user is typing, with its skills", async () => {
    const { hook, state } = composer();
    state.draft = "new text  ";
    state.skills = ["s1"];
    await act(
      () =>
        hook.result.current.outgoing?.onWithdrawSteer("q1") ??
        Promise.resolve(),
    );
    expect(state.draft).toBe("new text\n\nqueued text");
    expect(state.skills).toEqual(["s1", "s2"]);
  });

  it("edits a scheduled message in the draft with its skills", async () => {
    const { hook, input, state } = composer();
    state.skills = ["s1"];
    await act(
      () => hook.result.current.outgoing?.onEdit("m1") ?? Promise.resolve(),
    );
    expect(input.controller?.withdrawScheduled).toHaveBeenCalledWith("m1");
    expect(state.draft).toBe("later");
    expect(state.skills).toEqual(["s1", "s2"]);
  });

  it("sends, reschedules and deletes scheduled messages", async () => {
    const { hook, input, state } = composer();
    const at = new Date("2026-12-09T09:00:00Z");
    await act(async () => {
      await hook.result.current.outgoing?.onSendNow("m1");
      await hook.result.current.outgoing?.onReschedule("m1", at);
      await hook.result.current.outgoing?.onDelete("m2");
    });
    expect(input.controller?.sendScheduledNow).toHaveBeenCalledWith("m1");
    expect(input.controller?.reschedule).toHaveBeenCalledWith("m1", at);
    expect(input.controller?.withdrawScheduled).toHaveBeenCalledWith("m2");
    // Deleting gives nothing back to the draft.
    expect(state.draft).toBe("");
  });

  it("turns a failed queue action into a toast with a fallback text", async () => {
    const failing = controller();
    failing.sendScheduledNow.mockRejectedValueOnce(new Error(""));
    failing.withdrawSteer.mockRejectedValueOnce(new Error("gone"));
    const { hook } = composer({ controller: failing });
    await act(async () => {
      await hook.result.current.outgoing?.onSendNow("m1");
      await hook.result.current.outgoing?.onWithdrawSteer("q1");
    });
    expect(showToast).toHaveBeenCalledWith({
      title: "Couldn’t send the message",
      message: "Please try again.",
      tone: "error",
    });
    expect(showToast).toHaveBeenCalledWith({
      title: "Couldn’t withdraw the message",
      message: "gone",
      tone: "error",
    });
  });

  it("restores only non-empty texts and new skills", () => {
    const { hook, state } = composer();
    state.skills = ["s1"];
    act(() => {
      hook.result.current.restoreToDraft([
        { content: " ", skill_ids: ["s1"] },
        { content: "one", skill_ids: ["s1", "s2"] },
        { content: "two" },
      ]);
    });
    expect(state.draft).toBe("one\n\ntwo");
    expect(state.skills).toEqual(["s1", "s2"]);
    act(() => {
      hook.result.current.restoreToDraft([{ content: "  " }]);
    });
    expect(state.draft).toBe("one\n\ntwo");
  });
});
