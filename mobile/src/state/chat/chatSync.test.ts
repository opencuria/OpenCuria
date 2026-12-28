import type { HarnessPart } from "@opencuria/chat-core/harness";
import { describe, expect, it, vi } from "vitest";
import { ApiRequestError } from "@opencuria/client/api";
import { createClient } from "@opencuria/client/client";
import { ConnectionError } from "@opencuria/client/connection";
import type {
  HarnessPermissionRequest,
  HarnessQuestionRequest,
  HarnessSession,
} from "@opencuria/chat-core/harness";
import { ChatController } from "./chatController";
import type { ChatSync } from "./chatSync";
import {
  deferred,
  session,
  message,
  timeline,
  timelineKept,
  makeClient,
  openRoot,
} from "./chatController.fixtures";

describe("ChatSync", () => {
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
      const controller: ChatSync = new ChatController(client);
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

  it("ignores late workspace responses after a workspace switch", async () => {
    const a = deferred<HarnessSession[]>();
    const b = deferred<HarnessSession[]>();
    const { client } = makeClient();
    vi.mocked(client.harness.listSessions)
      .mockImplementationOnce(() => a.promise)
      .mockImplementationOnce(() => b.promise);
    const controller: ChatSync = new ChatController(client);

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

  it("does not select a notification after a newer selection supersedes its session refresh", async () => {
    const old = session("old");
    const target = session("new-session");
    const pending = deferred<HarnessSession[]>();
    const { client } = makeClient([old]);
    const controller: ChatSync = new ChatController(client);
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
    const controller: ChatSync = new ChatController(client);

    const stale = controller.openWorkspace("workspace-a", root.id);
    await controller.openWorkspace("workspace-b", other.id);
    pending.resolve([root]);
    await stale;

    expect(controller.getSnapshot().workspaceId).toBe("workspace-b");
    expect(controller.getSnapshot().activeSessionId).toBe(other.id);
    expect(timelineKept(client, root.id)).toBe(false);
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
    const controller: ChatSync = new ChatController(client);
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
    });
    const controller: ChatSync = new ChatController(client);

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
    const controller: ChatSync = new ChatController(client);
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

  it.each(["missing-session", "foreign-session"])(
    "rejects a notified %s after refreshing cached sessions",
    async (targetId) => {
      const old = session("old");
      const foreign = session("foreign-session", {
        workspace_id: "workspace-b",
      });
      const { client } = makeClient([old, foreign]);
      const controller: ChatSync = new ChatController(client);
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

  it("loads a part's detail inside the open chat only", async () => {
    const root = session("root");
    const { client } = makeClient([root, session("other")]);
    const tool = (id: string): HarnessPart => ({
      id,
      session_id: "root",
      type: "tool",
      state: "completed",
      title: "Shell",
      output: "",
      input: {},
      detail_loaded: false,
    });
    vi.mocked(client.harness.timeline).mockResolvedValue(
      timeline(root, [
        {
          ...message("a1", "assistant", ""),
          parts: [tool("part-1"), tool("part-2")],
        },
      ]),
    );
    const controller: ChatSync = new ChatController(client);
    await openRoot(controller);
    const part = await controller.requestPartDetail("root", "part-1");
    expect(client.harness.getPart).toHaveBeenCalledWith("root", "part-1");
    expect(part).toMatchObject({ output: "body", detail_loaded: true });
    await expect(
      controller.requestPartDetail("other", "part-1"),
    ).rejects.toThrow("Part is outside the active conversation");
    vi.mocked(client.harness.getPart).mockRejectedValueOnce(new Error(""));
    await expect(
      controller.requestPartDetail("root", "part-2"),
    ).rejects.toThrow();
    expect(controller.getSnapshot().error).toBe("Failed to load part details");
    controller.dispose();
  });

  it("keeps the open chat without a word while the server restarts", async () => {
    const root = session("root");
    const { client, realtime } = makeClient([root]);
    vi.mocked(client.harness.timeline).mockResolvedValue(
      timeline(root, [message("reply", "assistant", "Here")]),
    );
    const controller: ChatSync = new ChatController(client);
    await openRoot(controller);
    const away = new ApiRequestError(502, "Bad Gateway");

    vi.mocked(client.harness.listSessions).mockRejectedValueOnce(away);
    await expect(controller.refresh()).rejects.toBe(away);
    vi.mocked(client.harness.timeline).mockRejectedValueOnce(away);
    await expect(controller.refresh()).rejects.toBe(away);
    expect(controller.getSnapshot()).toMatchObject({
      loading: false,
      error: null,
      messages: [expect.objectContaining({ content: "Here" })],
    });

    // Back again: the socket reconnects and the chat is loaded once more.
    vi.mocked(client.harness.timeline).mockResolvedValue(
      timeline(root, [message("reply", "assistant", "Here again")]),
    );
    realtime.reconnect?.();
    await vi.waitFor(() => {
      expect(controller.getSnapshot().messages[0]?.content).toBe("Here again");
    });

    const refusal = new Error("No access");
    vi.mocked(client.harness.listSessions).mockRejectedValueOnce(refusal);
    await expect(controller.refresh()).rejects.toBe(refusal);
    expect(controller.getSnapshot().error).toBe("No access");
    controller.dispose();
  });

  it("names a silent server when there is no chat to show yet", async () => {
    const { client } = makeClient([session("root")]);
    const away = new ConnectionError();
    vi.mocked(client.harness.timeline).mockRejectedValue(away);
    const controller: ChatSync = new ChatController(client);
    await expect(controller.openWorkspace("workspace-a", "root")).rejects.toBe(
      away,
    );
    expect(controller.getSnapshot()).toMatchObject({
      loading: false,
      error: "The server did not answer. Check your connection and try again.",
    });
    controller.dispose();
  });
});
