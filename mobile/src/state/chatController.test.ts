import { describe, expect, it, vi } from "vitest";
import { ApiRequestError } from "@opencuria/client/api";
import { createClient, type OpenCuriaClient } from "@opencuria/client/client";
import type {
  HarnessMessage,
  HarnessPermissionRequest,
  HarnessQuestionRequest,
  HarnessSession,
} from "@opencuria/chat-core/harness";
import { ChatController } from "./chatController";

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}

function session(
  id: string,
  options: Partial<HarnessSession> = {},
): HarnessSession {
  return {
    id,
    workspace_id: options.workspace_id ?? "workspace-a",
    parent_id: options.parent_id ?? null,
    harness_id: "native",
    title: id,
    mode: "build",
    agent_name: options.agent_name ?? "build",
    model: options.model ?? "model-v1",
    reasoning_effort: "medium",
    status: options.status ?? "idle",
    unread: options.unread ?? false,
    manual_unread: options.manual_unread ?? false,
    cost: 0,
    tokens: {},
    ...options,
  };
}

function message(
  id: string,
  role: "user" | "assistant",
  content: string,
): HarnessMessage {
  return {
    id,
    session_id: "root",
    role,
    content,
    parts: [],
    created_at: `2026-01-01T00:00:0${id === "u1" ? "1" : "2"}.000Z`,
  };
}

interface TimelineFixture {
  session: HarnessSession;
  messages: HarnessMessage[];
  permissions?: HarnessPermissionRequest[];
  questions?: HarnessQuestionRequest[];
}

function timeline(
  owner: HarnessSession,
  messages: HarnessMessage[] = [],
  permissions: HarnessPermissionRequest[] = [],
  questions: HarnessQuestionRequest[] = [],
): TimelineFixture {
  return { session: owner, messages, permissions, questions };
}

/** A timeline of the session was requested and not given up again. */
function timelineKept(client: OpenCuriaClient, sessionId: string): boolean {
  return vi
    .mocked(client.harness.timeline)
    .mock.calls.some(([id, signal]) => id === sessionId && !signal?.aborted);
}

class FakeRealtime {
  isConnected = false;
  readonly handlers = new Map<string, Set<(payload: any) => void>>();
  readonly releases = vi.fn();
  readonly subscribeWorkspace = vi.fn(() => this.releases);
  readonly onReconnect = vi.fn((callback: () => void) => {
    this.reconnect = callback;
    return () => {
      this.reconnect = null;
    };
  });
  reconnect: (() => void) | null = null;

  on(event: string, callback: (payload: any) => void): () => void {
    const callbacks = this.handlers.get(event) ?? new Set();
    callbacks.add(callback);
    this.handlers.set(event, callbacks);
    return () => callbacks.delete(callback);
  }

  emit(event: string, payload: unknown): void {
    for (const callback of this.handlers.get(event) ?? []) callback(payload);
  }
}

function makeClient(initialSessions: HarnessSession[] = []) {
  const realtime = new FakeRealtime();
  const rows = new Map(initialSessions.map((item) => [item.id, item]));
  const harnessApi = {
    listSessions: vi.fn(async (workspaceId: string) =>
      [...rows.values()].filter((row) => row.workspace_id === workspaceId),
    ),
    createSession: vi.fn(async (workspaceId: string, input: any) => {
      const result = session(`created-${rows.size + 1}`, {
        workspace_id: workspaceId,
        status: "busy",
        model: input.model,
      });
      rows.set(result.id, result);
      return result;
    }),
    send: vi.fn(async (id: string) => rows.get(id)!),
    timeline: vi.fn(async (id: string) =>
      timeline(rows.get(id) ?? session(id)),
    ),
    getPart: vi.fn(async () => ({
      id: "detail-part",
      session_id: "root",
      type: "tool",
      state: "completed",
      title: "Detail",
      output: "body",
      input: {},
      detail_loaded: true,
    })),
    abort: vi.fn(async (id: string) => rows.get(id)!),
    edit: vi.fn(async (id: string) => rows.get(id)!),
    fork: vi.fn(async (id: string) => {
      const source = rows.get(id)!;
      const result = session(`${id}-fork`, {
        workspace_id: source.workspace_id,
        status: "idle",
      });
      rows.set(result.id, result);
      return result;
    }),
    rename: vi.fn(async (id: string, title: string) => ({
      ...rows.get(id)!,
      title,
    })),
    deleteSession: vi.fn(async (id: string) => {
      rows.delete(id);
    }),
    markRead: vi.fn(async () => undefined),
    markUnread: vi.fn(async () => undefined),
    dismissNotice: vi.fn(async () => undefined),
    resolvePermission: vi.fn(async () => ({ decision: "once" })),
    resolveQuestion: vi.fn(async () => ({ status: "answered" })),
    steer: vi.fn(async (_id: string, prompt: string) => ({
      id: `steer-${prompt}`,
      content: prompt,
      created_at: "2026-01-01T00:00:00.000Z",
    })),
    withdraw: vi.fn(async (_id: string, steerId: string) => ({
      id: steerId,
      content: "withdrawn text",
      created_at: "2026-01-01T00:00:00.000Z",
    })),
    scheduleMessage: vi.fn(async (id: string, input: any) => ({
      id: "scheduled-1",
      session_id: id,
      content: input.prompt,
      send_at: input.send_at,
      status: "pending",
      created_at: "2026-01-01T00:00:00.000Z",
    })),
    rescheduleMessage: vi.fn(),
    withdrawScheduledMessage: vi.fn(),
    sendScheduledMessage: vi.fn(async (id: string) => rows.get(id)!),
  };
  const api = { get: vi.fn(async () => [] as any[]) };
  return {
    client: {
      harness: harnessApi,
      api,
      realtime,
    } as unknown as OpenCuriaClient,
    realtime,
    rows,
  };
}

async function openRoot(controller: ChatController): Promise<void> {
  await controller.openWorkspace("workspace-a");
  await controller.openSession("root");
}

describe("ChatController", () => {
  it.each(["sessions/", "timeline", "todos"])(
    "stops loading and can retry when %s never responds",
    async (endpoint) => {
      vi.useFakeTimers();
      const root = session("root");
      const stalled = deferred<Response>();
      let shouldStall = true;
      const onAuthenticationExpired = vi.fn();
      const client = createClient({
        apiBaseUrl: "https://api.example/api/v1",
        wsBaseUrl: "https://api.example",
        getAccessToken: () => "access",
        getRefreshToken: () => "refresh",
        setTokens: vi.fn(),
        getOrganizationId: () => "org-a",
        onAuthenticationExpired,
        requestTimeoutMs: 1_000,
        fetch: vi.fn(async (input, init) => {
          expect(init?.headers).toMatchObject({
            Authorization: "Bearer access",
            "X-Organization-Id": "org-a",
          });
          const url = String(input);
          if (
            shouldStall &&
            (endpoint === "timeline"
              ? url.includes("/timeline")
              : url.endsWith(endpoint))
          ) {
            shouldStall = false;
            return stalled.promise;
          }
          const payload = url.endsWith("sessions/")
            ? [root]
            : url.includes("/timeline")
              ? timeline(root, [message("reply", "assistant", "Loaded reply")])
              : [];
          return new Response(JSON.stringify(payload));
        }),
      });
      const controller = new ChatController(client);
      try {
        const opening = controller.openWorkspace("workspace-a", root.id);
        const rejected = expect(opening).rejects.toMatchObject({
          code: "timeout",
        });
        await vi.advanceTimersByTimeAsync(1_000);
        await rejected;
        expect(controller.getSnapshot()).toMatchObject({
          loading: false,
          error:
            "The server request timed out. Check your connection and retry.",
        });
        expect(onAuthenticationExpired).not.toHaveBeenCalled();

        await controller.openWorkspace("workspace-a", root.id);
        expect(controller.getSnapshot()).toMatchObject({
          loading: false,
          error: null,
          activeSessionId: root.id,
          messages: [expect.objectContaining({ content: "Loaded reply" })],
        });
        const loaded = controller.getSnapshot();
        stalled.resolve(new Response(JSON.stringify([])));
        await vi.advanceTimersByTimeAsync(0);
        expect(controller.getSnapshot()).toBe(loaded);
      } finally {
        controller.dispose();
        client.realtime.dispose();
        vi.useRealTimers();
      }
    },
  );

  it("creates a separate chat while keeping the previous session running", async () => {
    const root = session("root", { status: "busy" });
    const { client } = makeClient([root]);
    const controller = new ChatController(client);
    await openRoot(controller);
    await controller.newChat("workspace-a");
    expect(controller.getSnapshot().activeSessionId).toBeNull();
    expect(controller.getSnapshot().busy).toBe(false);

    const created = await controller.send("another task", {
      model: "model-v2",
    });
    expect(client.harness.createSession).toHaveBeenCalledWith(
      "workspace-a",
      expect.objectContaining({ prompt: "another task", model: "model-v2" }),
    );
    expect(controller.getSnapshot().activeSessionId).toBe(created.id);
    expect(controller.getSnapshot().sessions).toEqual(
      expect.arrayContaining([root, created]),
    );
    expect(client.harness.send).not.toHaveBeenCalled();
    expect(client.harness.abort).not.toHaveBeenCalled();
    controller.dispose();
  });

  it("replaces the optimistic first prompt with an attachment once the server echoes it", async () => {
    const { client, rows } = makeClient();
    const controller = new ChatController(client);
    await controller.openWorkspace("workspace-a");
    // Upload mentions end with a separator space; the backend stores the
    // prompt stripped, so the echoed row differs only in surrounding space.
    const prompt =
      "What is shown here?\n@file:/workspace/.opencuria/user-uploaded/photo.jpg ";
    vi.mocked(client.harness.timeline).mockImplementation(async (id) =>
      timeline(rows.get(id)!, [
        {
          ...message("server-user", "user", prompt.trim()),
          session_id: id,
          position: 0,
        },
        {
          ...message("server-assistant", "assistant", ""),
          session_id: id,
          position: 1,
          completed_at: null,
        },
      ]),
    );

    await controller.send(prompt);

    const users = controller
      .getSnapshot()
      .messages.filter((row) => row.role === "user");
    expect(users.map((row) => row.id)).toEqual(["server-user"]);
    controller.dispose();
  });

  it("preserves the running chat when creating another chat is forbidden", async () => {
    const root = session("root", { status: "busy" });
    const { client } = makeClient([root]);
    const controller = new ChatController(client);
    await openRoot(controller);
    await controller.newChat("workspace-a");
    const forbidden = Object.assign(new Error("Forbidden"), { status: 403 });
    vi.mocked(client.harness.createSession).mockRejectedValueOnce(forbidden);

    await expect(controller.send("another task")).rejects.toBe(forbidden);
    expect(controller.getSnapshot()).toMatchObject({
      activeSessionId: null,
      sessions: [root],
      messages: [],
      busy: false,
      error: "Forbidden",
    });
    expect(client.harness.abort).not.toHaveBeenCalled();
    controller.dispose();
  });

  it("resumes Codex and permits same-provider send/edit while rejecting engine or provider changes", async () => {
    const root = session("root", {
      harness_id: "codex",
      model: "chatgpt/gpt-6.1-sol",
      reasoning_effort: "low",
    });
    const { client } = makeClient([root]);
    const controller = new ChatController(client);
    await openRoot(controller);
    expect(controller.getSnapshot().activeSession?.harness_id).toBe("codex");
    await expect(
      controller.send("wrong engine", { harnessId: "claude" }),
    ).rejects.toThrow("harness cannot be changed");
    await expect(
      controller.send("wrong provider", { model: "openrouter/vendor/model" }),
    ).rejects.toThrow("provider cannot be changed");
    await expect(
      controller.edit("u1", "wrong provider", {
        model: "openrouter/vendor/model",
      }),
    ).rejects.toThrow("provider cannot be changed");
    expect(client.harness.send).not.toHaveBeenCalled();
    expect(client.harness.edit).not.toHaveBeenCalled();
    await controller.send("continue", {
      harnessId: "codex",
      model: "chatgpt/gpt-6.1-sol",
      reasoningEffort: "ultra",
    });
    await controller.edit("u1", "edit", {
      harnessId: "codex",
      model: "chatgpt/gpt-6.1-sol",
      reasoningEffort: "low",
    });
    expect(client.harness.edit).toHaveBeenCalledWith(
      "root",
      "u1",
      expect.objectContaining({
        model: "chatgpt/gpt-6.1-sol",
        reasoning_effort: "low",
      }),
    );
    controller.dispose();
  });

  it("ignores late workspace responses after a workspace switch", async () => {
    const a = deferred<HarnessSession[]>();
    const b = deferred<HarnessSession[]>();
    const { client } = makeClient();
    vi.mocked(client.harness.listSessions)
      .mockImplementationOnce(() => a.promise)
      .mockImplementationOnce(() => b.promise);
    const controller = new ChatController(client);

    const openingA = controller.openWorkspace("workspace-a");
    const openingB = controller.openWorkspace("workspace-b");
    b.resolve([session("b", { workspace_id: "workspace-b" })]);
    await openingB;
    a.resolve([session("a")]);
    await openingA;

    expect(controller.getSnapshot().workspaceId).toBe("workspace-b");
    expect(controller.getSnapshot().sessions.map((row) => row.id)).toEqual([
      "b",
    ]);
    controller.dispose();
  });

  it("keeps a notification session selected when initial new-chat hydration finishes", async () => {
    const pending = deferred<HarnessSession[]>();
    const root = session("notified-session");
    const { client } = makeClient([root]);
    vi.mocked(client.harness.listSessions).mockReturnValue(pending.promise);
    const controller = new ChatController(client);

    const initial = controller.newChat("workspace-a");
    const notification = controller.openWorkspace("workspace-a", root.id);
    pending.resolve([root]);
    await Promise.all([initial, notification]);

    expect(controller.getSnapshot().activeSessionId).toBe(root.id);
    expect(timelineKept(client, root.id)).toBe(true);
    controller.dispose();
  });

  it("retries a failed notification workspace load without a foreground refresh", async () => {
    const pending = deferred<HarnessSession[]>();
    const root = session("notified-session");
    const { client } = makeClient([root]);
    vi.mocked(client.harness.listSessions)
      .mockRejectedValueOnce(new Error("Offline"))
      .mockImplementationOnce(() => pending.promise);
    const controller = new ChatController(client);

    await expect(
      controller.openWorkspace("workspace-a", root.id),
    ).rejects.toThrow("Offline");
    expect(controller.getSnapshot().loading).toBe(false);
    expect(controller.getSnapshot().error).toBe("Offline");

    const retry = controller.openWorkspace("workspace-a", root.id);
    expect(client.harness.listSessions).toHaveBeenCalledTimes(2);
    expect(controller.getSnapshot().loading).toBe(true);
    expect(controller.getSnapshot().error).toBeNull();
    pending.resolve([root]);
    await retry;

    expect(controller.getSnapshot().activeSessionId).toBe(root.id);
    expect(controller.getSnapshot().loading).toBe(false);
    expect(controller.getSnapshot().error).toBeNull();
    expect(timelineKept(client, root.id)).toBe(true);
    controller.dispose();
  });

  it("opens a newly notified session in an already loaded workspace", async () => {
    const old = session("old");
    const target = session("new-session");
    const { client, rows } = makeClient([old]);
    const controller = new ChatController(client);
    await controller.openWorkspace("workspace-a", old.id);
    rows.set(target.id, target);

    await controller.openWorkspace("workspace-a", target.id);

    expect(client.harness.listSessions).toHaveBeenCalledTimes(2);
    expect(controller.getSnapshot().activeSessionId).toBe(target.id);
    expect(timelineKept(client, target.id)).toBe(true);
    controller.dispose();
  });

  it.each(["missing-session", "foreign-session"])(
    "rejects a notified %s after refreshing cached sessions",
    async (targetId) => {
      const old = session("old");
      const foreign = session("foreign-session", {
        workspace_id: "workspace-b",
      });
      const { client } = makeClient([old, foreign]);
      const controller = new ChatController(client);
      await controller.openWorkspace("workspace-a", old.id);

      await expect(
        controller.openWorkspace("workspace-a", targetId),
      ).rejects.toThrow("Session does not belong to the active workspace");

      expect(client.harness.listSessions).toHaveBeenCalledTimes(2);
      expect(controller.getSnapshot().workspaceId).toBe("workspace-a");
      expect(controller.getSnapshot().activeSessionId).toBe(old.id);
      expect(timelineKept(client, targetId)).toBe(false);
      controller.dispose();
    },
  );

  it("does not select a notification after a newer selection supersedes its session refresh", async () => {
    const old = session("old");
    const target = session("new-session");
    const pending = deferred<HarnessSession[]>();
    const { client } = makeClient([old]);
    const controller = new ChatController(client);
    await controller.openWorkspace("workspace-a", old.id);
    vi.mocked(client.harness.listSessions).mockReturnValueOnce(pending.promise);

    const notification = controller.openWorkspace("workspace-a", target.id);
    await vi.waitFor(() =>
      expect(client.harness.listSessions).toHaveBeenCalledTimes(2),
    );
    await controller.newChat("workspace-a");
    pending.resolve([old, target]);
    await notification;

    expect(controller.getSnapshot().activeSessionId).toBeNull();
    expect(timelineKept(client, target.id)).toBe(false);
    controller.dispose();
  });

  it("lets a newer empty-chat selection supersede a pending notification", async () => {
    const pending = deferred<HarnessSession[]>();
    const root = session("notified-session");
    const { client } = makeClient([root]);
    vi.mocked(client.harness.listSessions).mockReturnValue(pending.promise);
    const controller = new ChatController(client);

    const notification = controller.openWorkspace("workspace-a", root.id);
    await controller.newChat("workspace-a");
    pending.resolve([root]);
    await notification;

    expect(controller.getSnapshot().activeSessionId).toBeNull();
    expect(timelineKept(client, root.id)).toBe(false);
    controller.dispose();
  });

  it("does not open a stale session in a different workspace", async () => {
    const pending = deferred<HarnessSession[]>();
    const root = session("notified-session");
    const other = session("other", { workspace_id: "workspace-b" });
    const { client } = makeClient([root, other]);
    vi.mocked(client.harness.listSessions).mockImplementation(async (id) =>
      id === "workspace-a" ? pending.promise : [other],
    );
    const controller = new ChatController(client);

    const stale = controller.openWorkspace("workspace-a", root.id);
    await controller.openWorkspace("workspace-b", other.id);
    pending.resolve([root]);
    await stale;

    expect(controller.getSnapshot().workspaceId).toBe("workspace-b");
    expect(controller.getSnapshot().activeSessionId).toBe(other.id);
    expect(timelineKept(client, root.id)).toBe(false);
    controller.dispose();
  });

  it("reduces streamed text/tool deltas in order without mutating prior snapshots", async () => {
    const root = session("root");
    const { client, realtime } = makeClient([root]);
    vi.mocked(client.harness.timeline).mockResolvedValue(timeline(root));
    const controller = new ChatController(client);
    await openRoot(controller);
    realtime.emit("harness.session_status", {
      workspace_id: "workspace-a",
      session_id: "root",
      status: "busy",
      message_id: "assistant-1",
    });
    const before = controller.getSnapshot();
    realtime.emit("harness.part_updated", {
      workspace_id: "workspace-a",
      session_id: "root",
      message_id: "assistant-1",
      part_id: "text-1",
      part_position: 1,
      delta: { text: "Hello" },
    });
    const afterText = controller.getSnapshot();
    realtime.emit("harness.part_updated", {
      workspace_id: "workspace-a",
      session_id: "root",
      message_id: "assistant-1",
      part_id: "tool-1",
      part_position: 2,
      delta: { tool_started: "shell", state: "running" },
    });
    const afterTool = controller.getSnapshot();

    expect(before.messages[0]?.content).toBe("");
    expect(before.messages[0]?.parts).toHaveLength(0);
    expect(afterText.messages[0]?.content).toBe("Hello");
    expect(afterTool.messages[0]?.parts.map((part) => part.id)).toEqual([
      "text-1",
      "tool-1",
    ]);
    expect(afterText.messages[0]?.parts).toHaveLength(1);
    expect(controller.getSnapshot()).toBe(afterTool);
    controller.dispose();
  });

  it("reuses 2,000 unchanged tool parts while publishing immutable streamed snapshots", async () => {
    const root = session("root", { status: "busy" });
    const { client, realtime } = makeClient([root]);
    const assistant = message("assistant", "assistant", "");
    assistant.parts = Array.from({ length: 2000 }, (_, index) => ({
      id: `tool-${index}`,
      position: index,
      session_id: "root",
      message_id: "assistant",
      type: "tool",
      state: "completed",
      title: "Read source",
      output: "Full detail",
      input: { tool: "read", arguments: { path: "/workspace/a" } },
      meta: { step: index },
      display: { summary: "Read source" },
      detail_loaded: true,
    }));
    vi.mocked(client.harness.timeline).mockResolvedValue(
      timeline(root, [assistant]),
    );
    const controller = new ChatController(client);
    await openRoot(controller);
    const before = controller.getSnapshot();
    const notify = vi.fn();
    const detach = controller.subscribe(notify);
    const event = {
      workspace_id: "workspace-a",
      session_id: "root",
      message_id: "assistant",
      part_id: "text",
      part_position: 2001,
      delta: { text: "Hello" },
    };
    realtime.emit("harness.part_updated", event);
    const first = controller.getSnapshot();
    realtime.emit("harness.part_updated", {
      ...event,
      delta: { text: " world" },
    });
    const second = controller.getSnapshot();
    expect(notify).toHaveBeenCalledTimes(2);
    expect(before.messages[0]!.content).toBe("");
    expect(first.messages[0]!.content).toBe("Hello");
    expect(second.messages[0]!.content).toBe("Hello world");
    for (let index = 0; index < 2000; index++) {
      expect(second.messages[0]!.parts[index]).toBe(
        before.messages[0]!.parts[index],
      );
    }
    expect(second.messages[0]!.parts[2000]).not.toBe(
      first.messages[0]!.parts[2000],
    );
    expect(Object.isFrozen(second.messages[0]!.parts)).toBe(true);
    expect(Object.isFrozen(second.messages[0]!.parts[2000])).toBe(true);
    realtime.emit("harness.part_updated", { ...event, workspace_id: "other" });
    expect(controller.getSnapshot()).toBe(second);
    expect(notify).toHaveBeenCalledTimes(2);
    detach();
    controller.dispose();
  });

  it("renders patch previews without refetching and refreshes after compaction", async () => {
    const root = session("root");
    const { client, realtime } = makeClient([root]);
    vi.mocked(client.harness.timeline).mockResolvedValue(timeline(root));
    const controller = new ChatController(client);
    await openRoot(controller);
    const event = {
      workspace_id: "workspace-a",
      session_id: "root",
      message_id: "assistant-1",
    };
    realtime.emit("harness.session_status", { ...event, status: "busy" });
    const loads = vi.mocked(client.harness.timeline).mock.calls.length;

    realtime.emit("harness.part_updated", {
      ...event,
      part_id: "patch-1",
      delta: { patch: "a.ts", display: { path: "a.ts", preview: [] } },
    });
    expect(client.harness.timeline).toHaveBeenCalledTimes(loads);
    expect(controller.getSnapshot().messages[0]?.parts[0]?.display?.path).toBe(
      "a.ts",
    );

    realtime.emit("harness.part_updated", {
      ...event,
      part_id: "compaction-1",
      delta: { compaction: true },
    });
    await vi.waitFor(() =>
      expect(client.harness.timeline).toHaveBeenCalledTimes(loads + 1),
    );
    controller.dispose();
  });

  it("keeps gated lineages and busy chats cached while evicting idle chats", async () => {
    const root = session("root");
    const child = session("child", { parent_id: "root" });
    const idle = ["s1", "s2", "s3", "s4", "s5", "s6"].map((id) => session(id));
    const { client, rows } = makeClient([
      root,
      child,
      session("busy", { status: "busy" }),
      ...idle,
    ]);
    const permission: HarnessPermissionRequest = {
      request_id: "gate-1",
      session_id: "child",
      workspace_id: "workspace-a",
      tool: "shell",
      pattern: "ls",
      title: "List files",
      status: "pending",
    };
    vi.mocked(client.harness.timeline).mockImplementation(async (id) =>
      timeline(rows.get(id)!, [], id === "child" ? [permission] : []),
    );
    const controller = new ChatController(client);
    await controller.openWorkspace("workspace-a");
    for (const id of ["root", "busy", ...idle.map((row) => row.id)]) {
      await controller.openSession(id);
    }
    // Opening reports `loading` synchronously only for an evicted transcript.
    const cached = async (id: string): Promise<boolean> => {
      const opening = controller.openSession(id);
      const hit = !controller.getSnapshot().loading;
      await opening;
      return hit;
    };

    expect(await cached("root")).toBe(true);
    expect(await cached("busy")).toBe(true);
    expect(await cached("s1")).toBe(false);
    controller.dispose();
  });

  it("loads child session timelines and exposes child gates with parent breadcrumbs", async () => {
    const root = session("root");
    const child = session("child", {
      parent_id: "root",
      agent_name: "explore",
    });
    const permission: HarnessPermissionRequest = {
      request_id: "gate-1",
      session_id: "child",
      workspace_id: "workspace-a",
      tool: "shell",
      pattern: "rm -rf /tmp",
      title: "Clean temporary files",
      status: "pending",
    };
    const question: HarnessQuestionRequest = {
      request_id: "question-1",
      session_id: "child",
      workspace_id: "workspace-a",
      questions: [{ question: "Which branch?" }],
      status: "pending",
    };
    const { client } = makeClient([root, child]);
    vi.mocked(client.harness.timeline).mockImplementation(async (id) =>
      timeline(
        id === "root" ? root : child,
        [],
        id === "child" ? [permission] : [],
        id === "child" ? [question] : [],
      ),
    );
    const controller = new ChatController(client);
    await openRoot(controller);

    await vi.waitFor(() => expect(timelineKept(client, "child")).toBe(true));
    expect(
      controller.getSnapshot().activeSessionLineage.map((row) => row.id),
    ).toEqual(["root"]);
    await vi.waitFor(() => {
      expect(
        controller.getSnapshot().permissions.map((row) => row.request_id),
      ).toEqual(["gate-1"]);
      expect(
        controller.getSnapshot().questions.map((row) => row.request_id),
      ).toEqual(["question-1"]);
    });
    controller.dispose();
  });

  it("shows the gates of subtasks from the chat's own response", async () => {
    const root = session("root");
    const child = session("child", {
      parent_id: "root",
      agent_name: "explore",
    });
    const permission: HarnessPermissionRequest = {
      request_id: "gate-1",
      session_id: "child",
      workspace_id: "workspace-a",
      tool: "shell",
      pattern: "rm -rf /tmp",
      title: "Clean temporary files",
      status: "pending",
    };
    const { client } = makeClient([root, child]);
    const release = deferred<TimelineFixture>();
    vi.mocked(client.harness.timeline).mockImplementation(async (id) =>
      id === "root" ? timeline(root, [], [permission]) : release.promise,
    );
    const controller = new ChatController(client);
    await openRoot(controller);

    // The subtask's own transcript is still on its way.
    expect(controller.getSnapshot()).toMatchObject({
      loading: false,
      permissions: [
        expect.objectContaining({
          request_id: "gate-1",
          agent_name: "explore",
        }),
      ],
    });
    release.resolve(timeline(child));
    controller.dispose();
  });

  it("requests the chat while the session list loads and takes the todos from it", async () => {
    const root = session("root");
    const list = deferred<HarnessSession[]>();
    const { client } = makeClient([root]);
    vi.mocked(client.harness.listSessions).mockReturnValue(list.promise);
    vi.mocked(client.harness.timeline).mockResolvedValue({
      ...timeline(root, [message("reply", "assistant", "Loaded reply")]),
      older_count: 0,
      todos: [
        {
          id: "t1",
          content: "Ship it",
          status: "pending",
          priority: "high",
          order: 0,
        },
      ],
    } as never);
    const controller = new ChatController(client);

    const opening = controller.openWorkspace("workspace-a", "root");
    // Both requests are on their way before either has answered.
    expect(client.harness.listSessions).toHaveBeenCalledTimes(1);
    expect(client.harness.timeline).toHaveBeenCalledTimes(1);
    expect(client.harness.timeline).toHaveBeenCalledWith(
      "root",
      expect.any(AbortSignal),
      { limit: 30 },
    );
    expect(controller.getSnapshot().messages).toEqual([]);

    list.resolve([root]);
    await opening;
    expect(client.harness.timeline).toHaveBeenCalledTimes(1);
    expect(client.api.get).not.toHaveBeenCalled();
    expect(controller.getSnapshot()).toMatchObject({
      loading: false,
      messages: [expect.objectContaining({ content: "Loaded reply" })],
      todos: [expect.objectContaining({ content: "Ship it" })],
    });
    controller.dispose();
  });

  it("does not let a prefetched chat drop a gate that arrived after it", async () => {
    const root = session("root");
    const list = deferred<HarnessSession[]>();
    const { client, realtime } = makeClient([root]);
    vi.mocked(client.harness.listSessions).mockReturnValue(list.promise);
    const controller = new ChatController(client);

    const opening = controller.openWorkspace("workspace-a", "root");
    const [prefetch] = vi.mocked(client.harness.timeline).mock.calls;
    // The prefetched response predates this gate.
    realtime.emit("harness.permission_required", {
      request_id: "gate-late",
      session_id: "root",
      workspace_id: "workspace-a",
      tool: "shell",
      pattern: "ls",
      title: "List files",
    });
    vi.mocked(client.harness.timeline).mockResolvedValueOnce(
      timeline(root, [], [
        {
          request_id: "gate-late",
          session_id: "root",
          workspace_id: "workspace-a",
          tool: "shell",
          pattern: "ls",
          title: "List files",
          status: "pending",
        },
      ]),
    );
    list.resolve([root]);
    await opening;

    expect(prefetch?.[1]?.aborted).toBe(true);
    expect(client.harness.timeline).toHaveBeenCalledTimes(2);
    expect(
      controller.getSnapshot().permissions.map((row) => row.request_id),
    ).toEqual(["gate-late"]);
    controller.dispose();
  });

  it("asks for todos separately from a backend that does not send them", async () => {
    const root = session("root");
    const { client } = makeClient([root]);
    vi.mocked(client.api.get).mockResolvedValue([
      {
        id: "t1",
        content: "Ship it",
        status: "pending",
        priority: "high",
        order: 0,
      },
    ]);
    const controller = new ChatController(client);
    await openRoot(controller);
    expect(client.api.get).toHaveBeenCalledWith("/harness/sessions/root/todos");
    expect(controller.getSnapshot().todos).toHaveLength(1);
    controller.dispose();
  });

  it("opens with the newest messages and adds the older ones in front", async () => {
    const root = session("root");
    const rows = Array.from({ length: 75 }, (_, position) => ({
      ...message(
        `m${position}`,
        position % 2 ? "assistant" : "user",
        `#${position}`,
      ),
      position,
    }));
    const { client } = makeClient([root]);
    vi.mocked(client.harness.timeline).mockImplementation(
      async (_id, _signal, range) => {
        let shown = rows.filter(
          (row) =>
            (range?.before === undefined || row.position < range.before) &&
            (range?.since === undefined || row.position >= range.since),
        );
        if (range?.limit !== undefined) shown = shown.slice(-range.limit);
        const first = shown[0]?.position ?? 0;
        return {
          ...timeline(root, structuredClone(shown)),
          older_count: first,
        } as never;
      },
    );
    const controller = new ChatController(client);
    const seen: number[] = [];
    controller.subscribe(() =>
      seen.push(controller.getSnapshot().messages.length),
    );
    await openRoot(controller);

    expect(vi.mocked(client.harness.timeline).mock.calls[0]?.[2]).toEqual({
      limit: 30,
    });
    await vi.waitFor(() =>
      expect(controller.getSnapshot().messages).toHaveLength(75),
    );
    expect(controller.getSnapshot()).toMatchObject({ partial: false });
    expect(controller.getSnapshot().messages.map((row) => row.content)).toEqual(
      rows.map((row) => row.content),
    );
    // The chat was shown with 30 messages before the rest arrived.
    expect(seen).toContain(30);
    expect(
      vi.mocked(client.harness.timeline).mock.calls.map((call) => call[2]),
    ).toEqual([{ limit: 30 }, { limit: 100, before: 45 }]);
    controller.dispose();
  });

  it("is partial until the older messages are there", async () => {
    const root = session("root");
    const page = deferred<unknown>();
    const rows = Array.from({ length: 40 }, (_, position) => ({
      ...message(
        `m${position}`,
        position % 2 ? "assistant" : "user",
        `#${position}`,
      ),
      position,
    }));
    const { client } = makeClient([root]);
    vi.mocked(client.harness.timeline).mockImplementation(
      async (_id, _signal, range) =>
        range?.before === undefined
          ? ({ ...timeline(root, rows.slice(-30)), older_count: 10 } as never)
          : ((await page.promise) as never),
    );
    const controller = new ChatController(client);
    await openRoot(controller);
    expect(controller.getSnapshot()).toMatchObject({ partial: true });
    page.resolve({ ...timeline(root, rows.slice(0, 10)), older_count: 0 });
    await vi.waitFor(() =>
      expect(controller.getSnapshot()).toMatchObject({ partial: false }),
    );
    expect(controller.getSnapshot().messages).toHaveLength(40);
    controller.dispose();
  });

  it("waits for an in-flight busy timeline before taking the post-idle snapshot", async () => {
    const root = session("root", { status: "busy" });
    const first = deferred<TimelineFixture>();
    const final = timeline(root, [
      message("answer", "assistant", "final answer"),
    ]);
    const { client, realtime } = makeClient([root]);
    vi.mocked(client.harness.timeline)
      .mockImplementationOnce(() => first.promise)
      .mockResolvedValueOnce(final);
    const controller = new ChatController(client);
    await controller.openWorkspace("workspace-a");
    const opening = controller.openSession("root");
    await Promise.resolve();
    realtime.emit("harness.session_status", {
      workspace_id: "workspace-a",
      session_id: "root",
      status: "idle",
    });
    first.resolve(timeline(root));
    await opening;
    await vi.waitFor(() =>
      expect(client.harness.timeline).toHaveBeenCalledTimes(2),
    );
    await vi.waitFor(() =>
      expect(controller.getSnapshot().messages[0]?.content).toBe(
        "final answer",
      ),
    );
    controller.dispose();
  });

  it("reconciles the current workspace after a realtime reconnect", async () => {
    const root = session("root");
    const { client, realtime } = makeClient([root]);
    const controller = new ChatController(client);
    await openRoot(controller);
    vi.mocked(client.harness.listSessions).mockResolvedValue([
      session("root", { title: "Updated title" }),
    ]);
    realtime.reconnect?.();
    await vi.waitFor(() =>
      expect(controller.getSnapshot().activeSession?.title).toBe(
        "Updated title",
      ),
    );
    expect(client.harness.timeline).toHaveBeenCalledTimes(2);
    controller.dispose();
  });

  it("releases realtime resources on dispose and ignores late responses", async () => {
    const pending = deferred<HarnessSession[]>();
    const { client, realtime } = makeClient();
    vi.mocked(client.harness.listSessions).mockReturnValue(pending.promise);
    const controller = new ChatController(client);
    let notifications = 0;
    controller.subscribe(() => {
      notifications += 1;
    });
    const opening = controller.openWorkspace("workspace-a");
    controller.dispose();
    const disposedNotifications = notifications;
    pending.resolve([session("late")]);
    await opening;

    expect(realtime.releases).toHaveBeenCalledOnce();
    expect(notifications).toBe(disposedNotifications);
    expect(controller.getSnapshot().sessions).toEqual([]);
  });

  it("shows a follow-up at once and keeps its row through the server echo", async () => {
    const root = session("root");
    const { client } = makeClient([root]);
    vi.mocked(client.harness.timeline).mockResolvedValue(
      timeline(root, [{ ...message("u1", "user", "existing"), position: 0 }]),
    );
    const controller = new ChatController(client);
    await openRoot(controller);
    const accepted = deferred<HarnessSession>();
    vi.mocked(client.harness.send).mockReturnValueOnce(accepted.promise);
    vi.mocked(client.harness.timeline).mockResolvedValue(
      timeline(session("root", { status: "busy" }), [
        { ...message("u1", "user", "existing"), position: 0 },
        { ...message("u2", "user", "next step"), position: 1 },
        {
          ...message("a2", "assistant", ""),
          position: 2,
          completed_at: null,
        },
      ]),
    );

    const sending = controller.send("next step ", { skillIds: ["skill"] });

    const shown = controller.getSnapshot().messages;
    expect(shown.map((row) => row.content)).toEqual(["existing", "next step"]);
    const prompt = shown[1]!;
    expect(prompt.id).toMatch(/^local-user-/);
    expect(prompt.skill_ids).toEqual(["skill"]);
    expect(Object.isFrozen(prompt)).toBe(true);

    accepted.resolve(session("root", { status: "busy" }));
    await sending;

    const rows = controller.getSnapshot().messages;
    expect(rows.map((row) => row.id)).toEqual(["u1", "u2", "a2"]);
    expect(rows[1]?.client_key).toBe(prompt.id);
    controller.dispose();
  });

  it("shows a new chat's first prompt while the chat is created", async () => {
    const { client, rows } = makeClient();
    const controller = new ChatController(client);
    await controller.openWorkspace("workspace-a");
    const created = deferred<HarnessSession>();
    vi.mocked(client.harness.createSession).mockImplementationOnce(
      () => created.promise,
    );
    vi.mocked(client.harness.timeline).mockImplementation(async (id) =>
      timeline(rows.get(id)!, [
        { ...message("u1", "user", "build it"), session_id: id, position: 0 },
      ]),
    );

    const sending = controller.send("build it");

    const pending = controller.getSnapshot().messages;
    expect(controller.getSnapshot().activeSessionId).toBeNull();
    expect(pending.map((row) => row.content)).toEqual(["build it"]);
    const key = pending[0]!.client_key;

    const result = session("created-1", { status: "busy" });
    rows.set(result.id, result);
    created.resolve(result);
    await sending;

    const transcript = controller.getSnapshot().messages;
    expect(transcript.map((row) => row.id)).toEqual(["u1"]);
    expect(transcript[0]?.client_key).toBe(key);
    controller.dispose();
  });

  it("shows a prompt while its attachments upload and sends the same row", async () => {
    const root = session("root");
    const { client } = makeClient([root]);
    vi.mocked(client.harness.timeline).mockResolvedValue(
      timeline(root, [{ ...message("u1", "user", "existing"), position: 0 }]),
    );
    const controller = new ChatController(client);
    await openRoot(controller);

    const dropPreview = controller.previewPrompt("What is this?");
    const preview = controller.getSnapshot().messages.at(-1)!;
    expect(preview.content).toBe("What is this?");

    const prompt =
      "What is this?\n@file:/workspace/.opencuria/user-uploaded/a.png";
    vi.mocked(client.harness.timeline).mockResolvedValue(
      timeline(session("root", { status: "busy" }), [
        { ...message("u1", "user", "existing"), position: 0 },
        { ...message("u2", "user", prompt), position: 1 },
      ]),
    );
    const sending = controller.send(prompt);
    const sent = controller.getSnapshot().messages;
    expect(sent).toHaveLength(2);
    expect(sent[1]).toMatchObject({ id: preview.id, content: prompt });
    await sending;
    dropPreview();

    const rows = controller.getSnapshot().messages;
    expect(rows.map((row) => row.id)).toEqual(["u1", "u2"]);
    expect(rows[1]?.client_key).toBe(preview.id);
    controller.dispose();
  });

  it("takes back a previewed prompt that is not sent", async () => {
    const root = session("root");
    const { client } = makeClient([root]);
    vi.mocked(client.harness.timeline).mockResolvedValue(
      timeline(root, [{ ...message("u1", "user", "existing"), position: 0 }]),
    );
    const controller = new ChatController(client);
    await openRoot(controller);
    const before = controller.getSnapshot().messages;

    const dropPreview = controller.previewPrompt("upload fails");
    expect(controller.getSnapshot().messages).toHaveLength(2);
    dropPreview();

    expect(controller.getSnapshot().messages).toEqual(before);
    await controller.newChat("workspace-a");
    const dropNew = controller.previewPrompt("new chat upload fails");
    expect(controller.getSnapshot().messages).toHaveLength(1);
    dropNew();
    expect(controller.getSnapshot().messages).toEqual([]);
    controller.dispose();
  });

  it("clears a new chat's prompt when the chat cannot be created", async () => {
    const { client } = makeClient();
    const controller = new ChatController(client);
    await controller.openWorkspace("workspace-a");
    vi.mocked(client.harness.createSession).mockRejectedValueOnce(
      new Error("No provider"),
    );

    await expect(controller.send("build it")).rejects.toThrow("No provider");

    expect(controller.getSnapshot().messages).toEqual([]);
    controller.dispose();
  });

  it("keeps failed-send transcripts server-owned and does not add a duplicate prompt", async () => {
    const root = session("root");
    const { client } = makeClient([root]);
    vi.mocked(client.harness.timeline).mockResolvedValue(
      timeline(root, [message("u1", "user", "existing")]),
    );
    const controller = new ChatController(client);
    await openRoot(controller);
    const before = controller.getSnapshot().messages;
    vi.mocked(client.harness.send).mockRejectedValueOnce(
      new Error("network timeout"),
    );

    await expect(controller.send("possibly persisted")).rejects.toThrow(
      "network timeout",
    );
    expect(controller.getSnapshot().messages).toEqual(before);
    expect(
      controller
        .getSnapshot()
        .messages.some((row) => row.content === "possibly persisted"),
    ).toBe(false);
    expect(controller.getSnapshot().error).toBe("network timeout");
    controller.dismissError();
    expect(controller.getSnapshot().error).toBeNull();
    controller.dispose();
  });

  it("forwards edit options and forks including a selected assistant answer", async () => {
    const root = session("root");
    const answer = {
      ...message("a1", "assistant", "answer"),
      completed_at: "2026-01-01T00:01:00Z",
    };
    const { client } = makeClient([root]);
    vi.mocked(client.harness.timeline).mockResolvedValue(
      timeline(root, [message("u1", "user", "prompt"), answer]),
    );
    const controller = new ChatController(client);
    await openRoot(controller);

    await controller.edit("u1", "edited prompt", {
      mode: "plan",
      model: "model-v2",
      reasoningEffort: "high",
      skillIds: ["skill-1"],
    });
    expect(client.harness.edit).toHaveBeenCalledWith("root", "u1", {
      prompt: "edited prompt",
      mode: "plan",
      model: "model-v2",
      reasoning_effort: "high",
      skill_ids: ["skill-1"],
    });
    await controller.fork("a1");
    expect(client.harness.fork).toHaveBeenCalledWith("root", {
      message_id: "a1",
    });
    expect(controller.getSnapshot().activeSessionId).toBe("root-fork");
    controller.dispose();
  });

  it("shows an edited prompt at once and replaces the stopped turn for good", async () => {
    const { client, realtime, rows } = makeClient([session("root")]);
    const original = { ...message("u1", "user", "fix VULN-004b"), position: 0 };
    const stopped = {
      ...message("a1", "assistant", ""),
      error: "aborted by user",
      finish: "aborted",
      completed_at: "2026-01-01T00:00:03.000Z",
      position: 1,
    };
    vi.mocked(client.harness.timeline).mockResolvedValue(
      timeline(rows.get("root")!, [original, stopped]),
    );
    const controller = new ChatController(client);
    await openRoot(controller);
    const sent = deferred<HarnessSession>();
    vi.mocked(client.harness.edit).mockReturnValueOnce(sent.promise);

    const editing = controller.edit("u1", "fix VULN-004");
    // The new text shows in the prompt's bubble; the stopped turn is gone.
    expect(controller.getSnapshot()).toMatchObject({
      busy: true,
      messages: [{ content: "fix VULN-004", client_key: "u1" }],
    });

    // The server starts the new run while the stopped one reports late.
    const busy = session("root", { status: "busy" });
    rows.set("root", busy);
    const event = { workspace_id: "workspace-a", session_id: "root" };
    realtime.emit("harness.session_status", {
      ...event,
      status: "busy",
      message_id: "a2",
      user_message_id: "u2",
    });
    realtime.emit("harness.part_updated", {
      ...event,
      message_id: "a1",
      part_id: "late",
      delta: { text: "late" },
    });
    realtime.emit("harness.session_status", {
      ...event,
      status: "idle",
      message_id: "a1",
    });
    vi.mocked(client.harness.timeline).mockResolvedValue(
      timeline(busy, [
        { ...message("u2", "user", "fix VULN-004"), position: 2 },
        { ...message("a2", "assistant", ""), position: 3 },
      ]),
    );
    sent.resolve(busy);
    await editing;

    const after = controller.getSnapshot();
    expect(after.messages.map((row) => row.id)).toEqual(["u2", "a2"]);
    expect(after.messages[0]?.client_key).toBe("u1");
    expect(after).toMatchObject({
      busy: true,
      error: null,
      activeSession: { status: "busy" },
    });
    // Opened once, refreshed once after the server accepted the edit.
    expect(client.harness.timeline).toHaveBeenCalledTimes(2);
    controller.dispose();
  });

  it("restores the transcript when the server rejects an edit", async () => {
    const { client, rows } = makeClient([session("root")]);
    const original = [
      { ...message("u1", "user", "prompt"), position: 0 },
      { ...message("a1", "assistant", "answer"), position: 1 },
    ];
    vi.mocked(client.harness.timeline).mockResolvedValue(
      timeline(rows.get("root")!, original),
    );
    const controller = new ChatController(client);
    await openRoot(controller);
    vi.mocked(client.harness.edit).mockRejectedValueOnce(
      new ApiRequestError(409, "Harness session already has an active run"),
    );

    await expect(controller.edit("u1", "edited")).rejects.toThrow("active run");
    expect(controller.getSnapshot()).toMatchObject({
      busy: false,
      error: "Harness session already has an active run",
      messages: [{ id: "u1" }, { id: "a1" }],
    });
    controller.dispose();
  });

  it("does not mark manual-unread sessions as read when opened", async () => {
    const root = session("root", { manual_unread: true, unread: true });
    const { client } = makeClient([root]);
    const controller = new ChatController(client);
    await openRoot(controller);
    expect(client.harness.markRead).not.toHaveBeenCalled();
    controller.dispose();
  });

  it("marks the open chat read when a reconnect finds its run finished meanwhile", async () => {
    const { client, realtime, rows } = makeClient([
      session("root", { status: "busy" }),
    ]);
    const controller = new ChatController(client);
    await openRoot(controller);
    expect(client.harness.markRead).not.toHaveBeenCalled();

    // The run finished while the app was in the background.
    rows.set("root", session("root", { status: "idle", unread: true }));
    realtime.reconnect!();
    await vi.waitFor(() =>
      expect(client.harness.markRead).toHaveBeenCalledWith("root"),
    );
    expect(controller.getSnapshot().sessions[0]).toMatchObject({
      status: "idle",
      unread: false,
    });
    controller.dispose();
  });

  it("keeps a manual-unread marker when a refresh reconciles the open chat", async () => {
    const { client, rows } = makeClient([session("root", { status: "busy" })]);
    const controller = new ChatController(client);
    await openRoot(controller);

    rows.set(
      "root",
      session("root", { status: "idle", unread: true, manual_unread: true }),
    );
    await controller.refresh();
    expect(client.harness.markRead).not.toHaveBeenCalled();
    expect(controller.getSnapshot().sessions[0]?.unread).toBe(true);
    controller.dispose();
  });
});

describe("ChatController steering and scheduled messages", () => {
  it("queues a steer for the running turn and keeps socket snapshots authoritative", async () => {
    const root = session("root", { status: "busy" });
    const { client, realtime } = makeClient([root]);
    const controller = new ChatController(client);
    await openRoot(controller);

    await controller.steer("Use pnpm", { model: "model-v1" });

    expect(client.harness.steer).toHaveBeenCalledWith("root", "Use pnpm");
    expect(controller.getSnapshot().steers.map((steer) => steer.id)).toEqual([
      "steer-Use pnpm",
    ]);
    realtime.emit("harness.steer_queue", {
      workspace_id: "workspace-a",
      session_id: "root",
      steers: [],
    });
    expect(controller.getSnapshot().steers).toEqual([]);
    realtime.emit("harness.steer_queue", {
      workspace_id: "workspace-b",
      session_id: "root",
      steers: [{ id: "foreign", content: "x", created_at: "now" }],
    });
    expect(controller.getSnapshot().steers).toEqual([]);
    controller.dispose();
  });

  it("sends a regular turn when the run ended before the steer arrived", async () => {
    const root = session("root", { status: "busy" });
    const { client } = makeClient([root]);
    vi.mocked(client.harness.steer).mockRejectedValueOnce(
      new ApiRequestError(409, "ended", "no_active_run"),
    );
    const controller = new ChatController(client);
    await openRoot(controller);

    await controller.steer("Also add tests", { model: "model-v2" });

    expect(client.harness.send).toHaveBeenCalledWith(
      "root",
      expect.objectContaining({ prompt: "Also add tests", model: "model-v2" }),
    );
    controller.dispose();
  });

  it("returns undelivered steers on stop and drops withdrawn ones", async () => {
    const root = session("root", { status: "busy" });
    const { client, realtime } = makeClient([root]);
    const controller = new ChatController(client);
    await openRoot(controller);
    realtime.emit("harness.steer_queue", {
      workspace_id: "workspace-a",
      session_id: "root",
      steers: [
        { id: "a", content: "First", created_at: "now" },
        { id: "b", content: "Second", created_at: "now" },
      ],
    });

    expect(await controller.withdrawSteer("a")).toBe("withdrawn text");
    expect(controller.getSnapshot().steers.map((steer) => steer.id)).toEqual([
      "b",
    ]);
    expect(await controller.stop()).toEqual(["Second"]);
    expect(client.harness.abort).toHaveBeenCalledWith("root");
    expect(controller.getSnapshot().steers).toEqual([]);
    controller.dispose();
  });

  it("hydrates scheduled messages from the timeline and follows snapshots", async () => {
    const root = session("root");
    const { client, realtime } = makeClient([root]);
    const later = {
      id: "s-2",
      session_id: "root",
      content: "Later",
      send_at: "2026-01-03T09:00:00.000Z",
      status: "pending" as const,
      created_at: "2026-01-01T00:00:00.000Z",
    };
    vi.mocked(client.harness.timeline).mockResolvedValueOnce({
      ...timeline(root),
      scheduled_messages: [later],
    });
    const controller = new ChatController(client);
    await openRoot(controller);
    expect(controller.getSnapshot().scheduled).toEqual([later]);

    const sendAt = new Date("2026-01-02T09:00:00.000Z");
    await controller.schedule("Check CI", sendAt, { model: "model-v1" });
    expect(client.harness.scheduleMessage).toHaveBeenCalledWith(
      "root",
      expect.objectContaining({
        prompt: "Check CI",
        send_at: sendAt.toISOString(),
        model: "model-v1",
      }),
    );
    // Earliest first, whatever order the messages arrived in.
    expect(controller.getSnapshot().scheduled.map((row) => row.id)).toEqual([
      "scheduled-1",
      "s-2",
    ]);
    realtime.emit("harness.scheduled_messages", {
      workspace_id: "workspace-a",
      session_id: "root",
      messages: [{ ...later, status: "failed", error: "Workspace stopped" }],
    });
    expect(controller.getSnapshot().scheduled).toEqual([
      { ...later, status: "failed", error: "Workspace stopped" },
    ]);

    vi.mocked(client.harness.withdrawScheduledMessage).mockRejectedValueOnce(
      new ApiRequestError(404, "gone", "not_found"),
    );
    expect(await controller.withdrawScheduled("s-2")).toBeNull();
    expect(controller.getSnapshot().scheduled).toEqual([]);

    await controller.sendScheduledNow("s-3");
    expect(client.harness.sendScheduledMessage).toHaveBeenCalledWith(
      "root",
      "s-3",
    );
    controller.dispose();
  });

  it("loads the user message of a run this client did not start", async () => {
    const root = session("root");
    const { client, realtime } = makeClient([root]);
    const controller = new ChatController(client);
    await openRoot(controller);
    vi.mocked(client.harness.timeline).mockClear();

    realtime.emit("harness.session_status", {
      workspace_id: "workspace-a",
      session_id: "root",
      status: "busy",
      message_id: "assistant-9",
      user_message_id: "user-9",
    });

    await vi.waitFor(() => expect(timelineKept(client, "root")).toBe(true));
    controller.dispose();
  });
});
