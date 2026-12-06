import { describe, expect, it, vi } from "vitest";
import { createClient } from "@opencuria/client/client";
import type {
  HarnessPermissionRequest,
  HarnessQuestionRequest,
  HarnessSession,
} from "@opencuria/chat-core/harness";
import { ChatController } from "./chatController";
import {
  deferred,
  session,
  message,
  timeline,
  timelineKept,
  makeClient,
  openRoot,
} from "./chatController.fixtures";
import type { HarnessTimeline } from "@opencuria/client/types/harness";

describe("ChatController", () => {
  it.each(["sessions/", "timeline"])(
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
        fetch: vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
          expect(init?.headers).toMatchObject({
            Authorization: "Bearer access",
            "X-Organization-Id": "org-a",
          });
          const url = input instanceof Request ? input.url : input.toString();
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
    await vi.waitFor(() => {
      expect(client.harness.listSessions).toHaveBeenCalledTimes(2);
    });
    await controller.newChat("workspace-a");
    pending.resolve([old, target]);
    await notification;

    expect(controller.getSnapshot().activeSessionId).toBeNull();
    expect(timelineKept(client, target.id)).toBe(false);
    controller.dispose();
  });

  it("does not open a stale session in a different workspace", async () => {
    const pending = deferred<HarnessSession[]>();
    const root = session("notified-session");
    const other = session("other", { workspace_id: "workspace-b" });
    const { client } = makeClient([root, other]);
    vi.mocked(client.harness.listSessions).mockImplementation((id) =>
      Promise.resolve(id === "workspace-a" ? pending.promise : [other]),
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
    vi.mocked(client.harness.timeline).mockImplementation((id) =>
      Promise.resolve(
        timeline(
          rows.get(id) ?? session(id),
          [],
          id === "child" ? [permission] : [],
        ),
      ),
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
    vi.mocked(client.harness.timeline).mockImplementation((id) =>
      Promise.resolve(
        timeline(
          id === "root" ? root : child,
          [],
          id === "child" ? [permission] : [],
          id === "child" ? [question] : [],
        ),
      ),
    );
    const controller = new ChatController(client);
    await openRoot(controller);

    await vi.waitFor(() => {
      expect(timelineKept(client, "child")).toBe(true);
    });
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
    const release = deferred<HarnessTimeline>();
    vi.mocked(client.harness.timeline).mockImplementation((id) =>
      Promise.resolve(
        id === "root" ? timeline(root, [], [permission]) : release.promise,
      ),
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
      timeline(
        root,
        [],
        [
          {
            request_id: "gate-late",
            session_id: "root",
            workspace_id: "workspace-a",
            tool: "shell",
            pattern: "ls",
            title: "List files",
            status: "pending",
          },
        ],
      ),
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

  it("opens with the newest messages and adds the older ones in front", async () => {
    const root = session("root");
    const rows = Array.from({ length: 75 }, (_, position) => ({
      ...message(
        `m${String(position)}`,
        position % 2 ? "assistant" : "user",
        `#${String(position)}`,
      ),
      position,
    }));
    const { client } = makeClient([root]);
    vi.mocked(client.harness.timeline).mockImplementation(
      (_id, _signal, range) => {
        const before = range?.before ?? Number.POSITIVE_INFINITY;
        const since = range?.since ?? 0;
        const limit = range?.limit ?? null;
        let shown = rows.filter(
          (row) => row.position < before && row.position >= since,
        );
        if (limit !== null) shown = shown.slice(-limit);
        const first = shown[0]?.position ?? 0;
        return Promise.resolve({
          ...timeline(root, structuredClone(shown)),
          older_count: first,
        });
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
    await vi.waitFor(() => {
      expect(controller.getSnapshot().messages).toHaveLength(75);
    });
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

  it("waits for an in-flight busy timeline before taking the post-idle snapshot", async () => {
    const root = session("root", { status: "busy" });
    const first = deferred<HarnessTimeline>();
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
    await vi.waitFor(() => {
      expect(client.harness.timeline).toHaveBeenCalledTimes(2);
    });
    await vi.waitFor(() => {
      expect(controller.getSnapshot().messages[0]?.content).toBe(
        "final answer",
      );
    });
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
    await vi.waitFor(() => {
      expect(controller.getSnapshot().activeSession?.title).toBe(
        "Updated title",
      );
    });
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
});
