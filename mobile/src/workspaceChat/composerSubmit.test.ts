import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  buildHarnessSession,
  buildScheduledMessage,
} from "@opencuria/chat-core/harness.fixtures";
import { buildScheduledTask } from "@opencuria/chat-core/scheduledTasks.fixtures";
import { buildWorkspace } from "@opencuria/client/types/workspaces.fixtures";
import { ChatDraftStore } from "../state/chatDrafts";
import { EMPTY_CHAT } from "../state/chat/chatSnapshot";
import { ChatNavigator } from "./chatNavigator";
import { buildRecentEntry } from "./workspaceChat.fixtures";
import type { ChatController } from "../state/chat/chatController";
import {
  finishPromptEdit,
  scheduleSubmission,
  sendSubmission,
  submitPromptEdit,
  type ComposerContext,
} from "./composerSubmit";

type ComposerClient = NonNullable<ComposerContext["client"]>;
type ComposerController = NonNullable<ComposerContext["controller"]>;

const mocks = vi.hoisted(() => ({
  upload: vi.fn<(...args: unknown[]) => Promise<string[]>>(),
  toast: vi.fn(),
}));
vi.mock("../platform/pickers", () => ({ uploadAttachments: mocks.upload }));
vi.mock("../ui/toast", () => ({ showToast: mocks.toast }));

const photo = { id: "photo", uri: "file:///photo.jpg", name: "photo.jpg" };
const submission = { text: "hello", skillIds: ["skill-1"], attachments: [] };

function controller(
  status: "idle" | "busy" = "idle",
  sessionId: string | null = "s1",
) {
  const snapshot = {
    ...EMPTY_CHAT,
    activeSessionId: sessionId,
    activeSession: sessionId
      ? buildHarnessSession({ id: sessionId, status })
      : null,
  };
  return {
    getSnapshot: vi.fn(() => snapshot),
    previewPrompt: vi.fn(() => vi.fn()),
    steer: vi.fn(() => Promise.resolve()),
    send: vi.fn<ComposerController["send"]>(() =>
      Promise.resolve(buildHarnessSession({ mode: "plan" })),
    ),
    edit: vi.fn(() => Promise.resolve(buildHarnessSession())),
    schedule: vi.fn(() => Promise.resolve(buildScheduledMessage())),
    scheduleChat: vi.fn<ChatController["scheduleChat"]>(() =>
      Promise.resolve(buildScheduledTask()),
    ),
  } satisfies ComposerController;
}

function client() {
  return { files: { uploadWith: vi.fn() } } satisfies ComposerClient;
}

function context(
  chat: ReturnType<typeof controller>,
  change: Partial<ComposerContext> = {},
) {
  const navigator = new ChatNavigator();
  navigator.request({ workspaceId: "w1" });
  const value = {
    client: client(),
    controller: chat,
    workspace: buildWorkspace({ id: "w1" }),
    activeSessionId: chat.getSnapshot().activeSessionId,
    navigationReady: true,
    ready: true,
    activeIsSubtask: false,
    chatUnavailable: false,
    harness: "native" as const,
    mode: "build" as const,
    model: "fast",
    effort: "low",
    outbox: new ChatDraftStore(null).outbox,
    setDraft: vi.fn(),
    followDraft: vi.fn(() => vi.fn()),
    setAttachments: vi.fn(),
    setSkillIds: vi.fn(),
    setMode: vi.fn(),
    rememberModel: vi.fn(),
    navigator,
    loadOverview: vi.fn(() => Promise.resolve()),
    setError: vi.fn(),
    onScheduledTask: vi.fn(),
    ...change,
  };
  return value;
}

beforeEach(() => {
  mocks.upload.mockReset();
  mocks.upload.mockResolvedValue(["/workspace/.uploads/photo.jpg"]);
  mocks.toast.mockReset();
});

const onNoted = vi.fn();

describe("sendSubmission", () => {
  it("sends with the run choice and adopts the mode", async () => {
    const chat = controller();
    const ctx = context(chat);
    await sendSubmission(ctx, submission, onNoted);
    expect(chat.send).toHaveBeenCalledWith("hello", {
      harnessId: "native",
      mode: "build",
      model: "fast",
      reasoningEffort: "low",
      skillIds: ["skill-1"],
      onNoted,
      mayOpen: expect.any(Function) as () => boolean,
    });
    expect(ctx.setMode).toHaveBeenCalledWith("plan");
    expect(ctx.loadOverview).toHaveBeenCalledWith(true);
    expect(ctx.followDraft).not.toHaveBeenCalled();
  });

  it("remembers what the server accepted, even once the user moved on", async () => {
    const chat = controller();
    const ctx = context(chat, { harness: "claude", model: "sonnet" });
    chat.send.mockImplementation(() => {
      ctx.navigator.request({ workspaceId: "w2" });
      return Promise.resolve(
        buildHarnessSession({
          harness_id: "claude",
          mode: "plan",
          model: "",
          reasoning_effort: "high",
        }),
      );
    });
    await sendSubmission(ctx, submission, onNoted);
    expect(ctx.rememberModel).toHaveBeenCalledWith(
      buildRecentEntry("sonnet", {
        effort: "high",
        harnessId: "claude",
        mode: "plan",
      }),
    );
    expect(ctx.setDraft).not.toHaveBeenCalled();
  });

  it("opens a new chat only while the user waits for it", async () => {
    const chat = controller("idle", null);
    const ctx = context(chat, { activeSessionId: null });
    const send = vi.fn<ComposerController["send"]>(() =>
      Promise.resolve(buildHarnessSession()),
    );
    chat.send = send;
    await sendSubmission(ctx, submission, onNoted);
    const mayOpen = send.mock.lastCall?.[1]?.mayOpen;
    expect(mayOpen?.()).toBe(true);
    ctx.navigator.show({ workspaceId: "w1", newChat: true });
    expect(mayOpen?.()).toBe(true);
    ctx.navigator.request({ workspaceId: "w1", newChat: true });
    expect(mayOpen?.()).toBe(false);
  });

  it("remembers nothing for a rejected message or an agent's default", async () => {
    const chat = controller();
    chat.send.mockRejectedValueOnce(new Error("down"));
    const ctx = context(chat, { model: "" });
    await expect(sendSubmission(ctx, submission, onNoted)).rejects.toThrow(
      "down",
    );
    chat.send.mockResolvedValueOnce(buildHarnessSession({ model: "" }));
    await sendSubmission(ctx, submission, onNoted);
    expect(ctx.rememberModel).not.toHaveBeenCalled();
  });

  it("steers a running agent and previews nothing", async () => {
    const chat = controller("busy");
    const ctx = context(chat);
    await sendSubmission(ctx, { ...submission, attachments: [photo] }, onNoted);
    expect(chat.steer).toHaveBeenCalledWith(
      expect.stringContaining("/workspace/.uploads/photo.jpg"),
      expect.objectContaining({ model: "fast", onNoted }),
    );
    expect(chat.send).not.toHaveBeenCalled();
    expect(chat.previewPrompt).not.toHaveBeenCalled();
  });

  it("shows the text while attachments upload and drops it when the chat changes", async () => {
    const chat = controller("idle", null);
    const stopFollowing = vi.fn();
    const ctx = context(chat, {
      activeSessionId: null,
      followDraft: vi.fn(() => stopFollowing),
    });
    const dropPreview = vi.fn();
    chat.previewPrompt.mockReturnValue(dropPreview);
    mocks.upload.mockImplementation(() => {
      ctx.navigator.request({ workspaceId: "w2" });
      return Promise.resolve(["/workspace/.uploads/photo.jpg"]);
    });
    await expect(
      sendSubmission(ctx, { ...submission, attachments: [photo] }, onNoted),
    ).rejects.toThrow(/changed before sending/);
    expect(chat.previewPrompt).toHaveBeenCalledWith("hello", expect.anything());
    expect(dropPreview).toHaveBeenCalled();
    expect(stopFollowing).toHaveBeenCalled();
    expect(chat.send).not.toHaveBeenCalled();
  });

  it("refuses to send while the chat cannot take a message or is empty", async () => {
    await expect(
      sendSubmission(
        context(controller(), { ready: false }),
        submission,
        onNoted,
      ),
    ).rejects.toThrow(/Choose an available, running workspace before sending/);
    await expect(
      sendSubmission(
        context(controller()),
        { ...submission, text: " " },
        onNoted,
      ),
    ).rejects.toThrow("Attach a file or enter a message first.");
  });
});

describe("submitPromptEdit", () => {
  it("restarts the chat from the edited prompt", async () => {
    const chat = controller();
    chat.edit.mockResolvedValue(buildHarnessSession({ model: "deep" }));
    const target = { messageId: "m1", sessionId: "s1" };
    const ctx = context(chat);
    await submitPromptEdit(ctx, target, submission, onNoted);
    expect(ctx.rememberModel).toHaveBeenCalledWith(
      expect.objectContaining({ id: "deep" }),
    );
    expect(chat.edit).toHaveBeenCalledWith(
      "m1",
      "hello",
      expect.objectContaining({ skillIds: ["skill-1"], onNoted }),
      "s1",
    );
  });

  it("refuses in a chat that takes none and when the conversation changed", async () => {
    const chat = controller();
    await expect(
      submitPromptEdit(
        context(chat, { chatUnavailable: true }),
        { messageId: "m1", sessionId: "s1" },
        submission,
        onNoted,
      ),
    ).rejects.toThrow(/before editing a message/);
    await expect(
      submitPromptEdit(
        context(chat),
        { messageId: "m1", sessionId: "other" },
        submission,
        onNoted,
      ),
    ).rejects.toThrow(/conversation changed/);
    expect(chat.edit).not.toHaveBeenCalled();
  });
});

describe("finishPromptEdit", () => {
  it("reloads the chat lists quietly", async () => {
    const ctx = context(controller());
    await finishPromptEdit(ctx);
    expect(ctx.loadOverview).toHaveBeenCalledWith(true);
  });
});

describe("scheduleSubmission", () => {
  const at = new Date("2026-12-24T09:00:00Z");

  it("schedules a message in an open chat", async () => {
    const chat = controller();
    const ctx = context(chat);
    await scheduleSubmission(ctx, submission, at, onNoted);
    expect(chat.schedule).toHaveBeenCalledWith(
      "hello",
      at,
      expect.objectContaining({ mode: "build", onNoted }),
    );
  });

  it("turns a new chat into a scheduled task", async () => {
    const chat = controller("idle", null);
    const ctx = context(chat, { activeSessionId: null });
    await scheduleSubmission(ctx, submission, at, onNoted);
    expect(chat.scheduleChat).toHaveBeenCalledWith(
      expect.objectContaining({
        ...{ workspace_id: "w1", prompt: "hello", recurrence: "once" },
      }),
      onNoted,
    );
    expect(ctx.onScheduledTask).toHaveBeenCalled();
    expect(mocks.toast).toHaveBeenCalledWith(
      expect.objectContaining({ title: "New chat scheduled" }),
    );
    expect(chat.schedule).not.toHaveBeenCalled();
  });

  it("shows the chat an earlier try started instead of announcing a task", async () => {
    const chat = controller("idle", null);
    chat.scheduleChat.mockResolvedValueOnce(null);
    const ctx = context(chat, { activeSessionId: null });
    await scheduleSubmission(ctx, submission, at, onNoted);
    expect(ctx.loadOverview).toHaveBeenCalledWith(true);
    expect(ctx.onScheduledTask).not.toHaveBeenCalled();
    expect(mocks.toast).not.toHaveBeenCalled();
  });
});
