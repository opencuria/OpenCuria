import { describe, expect, it, vi } from "vitest";
import type { HarnessSession } from "@opencuria/chat-core/harness";
import { ChatController } from "./chatController";
import type { ChatEvents } from "./chatEvents";
import {
  deferred,
  session,
  message,
  timeline,
  makeClient,
  openRoot,
} from "./chatController.fixtures";
import { sameFields } from "../same";
import type { HarnessTimeline } from "@opencuria/client/types/harness";

describe("ChatEvents", () => {
  it("reduces streamed text/tool deltas in order without mutating prior snapshots", async () => {
    const root = session("root");
    const { client, realtime } = makeClient([root]);
    vi.mocked(client.harness.timeline).mockResolvedValue(timeline(root));
    const controller: ChatEvents = new ChatController(client);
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

  it("loads the chat again when streamed text got lost on the way", async () => {
    const root = session("root", { status: "busy" });
    const { client, realtime } = makeClient([root]);
    const reply = message("a1", "assistant", "");
    vi.mocked(client.harness.timeline).mockResolvedValue(
      timeline(root, [reply]),
    );
    const controller: ChatEvents = new ChatController(client);
    await openRoot(controller);
    const piece = (text: string, text_offset: number) => {
      realtime.emit("harness.part_updated", {
        workspace_id: "workspace-a",
        session_id: "root",
        message_id: "a1",
        part_id: "text-1",
        part_position: 1,
        text_offset,
        delta: { text },
      });
    };
    const loads = () => vi.mocked(client.harness.timeline).mock.calls.length;
    const before = loads();

    piece("Hello", 0);
    piece(" world", 5);
    expect(loads()).toBe(before);

    // " and" never arrived; the server's copy of the part has it.
    vi.mocked(client.harness.timeline).mockResolvedValue(
      timeline(root, [
        {
          ...reply,
          content: "Hello world and all",
          parts: [
            {
              id: "text-1",
              session_id: "root",
              type: "text",
              state: "running",
              title: "",
              output: "Hello world and all",
            },
          ],
        },
      ]),
    );
    piece(" all", 15);
    piece("!", 19);
    await vi.waitFor(() => {
      expect(controller.getSnapshot().messages[0]?.parts).toEqual([
        expect.objectContaining({ output: "Hello world and all!" }),
      ]);
    });
    expect(loads()).toBe(before + 1);
    controller.dispose();
  });

  it("changes only the messages for a token of a streaming reply", async () => {
    const root = session("root", { status: "busy" });
    const child = session("child", { parent_id: "root", status: "busy" });
    const { client, realtime } = makeClient([root, child, session("other")]);
    const permission = {
      request_id: "gate-1",
      session_id: "child",
      workspace_id: "workspace-a",
      tool: "shell",
      pattern: "ls",
      title: "List files",
    };
    const todo = {
      id: "t1",
      content: "Test",
      status: "pending" as const,
      priority: "medium" as const,
      order: 0,
    };
    vi.mocked(client.harness.timeline).mockImplementation((id) =>
      Promise.resolve(
        id === "root"
          ? {
              ...timeline(root, [message("a1", "assistant", "")], [permission]),
              todos: [todo],
            }
          : timeline(child, [], [permission]),
      ),
    );
    const controller = new ChatController(client);
    await openRoot(controller);
    const { messages: before, ...shell } = controller.getSnapshot();
    expect(shell).toMatchObject({ permissions: [permission], busy: true });
    const token = (sessionId: string, messageId: string) => {
      realtime.emit("harness.part_updated", {
        workspace_id: "workspace-a",
        session_id: sessionId,
        message_id: messageId,
        part_id: `${sessionId}-text`,
        part_position: 1,
        delta: { text: "Hello" },
      });
    };

    token("root", "a1");
    const { messages: after, ...shellAfter } = controller.getSnapshot();
    expect(after[0]?.content).toBe("Hello");
    expect(after).not.toBe(before);
    expect(sameFields(shell, shellAfter)).toBe(true);
    // A subtask's reply changes nothing of the chat on screen.
    token("child", "c1");
    expect(
      sameFields(controller.getSnapshot(), {
        ...shellAfter,
        messages: after,
      }),
    ).toBe(true);
    controller.dispose();
  });

  it.each([
    { chat: "a chat stored without a model", stored: "", after: "" },
    {
      chat: "a chat with a chosen model",
      stored: "model-v1",
      after: "run-model",
    },
  ])("keeps $chat on its model setting", async ({ stored, after }) => {
    const root = session("root", { model: stored });
    const { client, realtime } = makeClient([root]);
    vi.mocked(client.harness.timeline).mockResolvedValue(timeline(root));
    const controller: ChatEvents = new ChatController(client);
    await openRoot(controller);
    for (const status of ["busy", "idle"] as const)
      realtime.emit("harness.session_status", {
        workspace_id: "workspace-a",
        session_id: "root",
        status,
        message_id: "assistant-1",
        model: "run-model",
        reasoning_effort: "",
      });
    // The event names the model the run used: a chat without one keeps
    // following its agent's default.
    expect(controller.getSnapshot().activeSession?.model).toBe(after);
    expect(controller.getSnapshot().messages[0]?.model).toBe("run-model");
    controller.dispose();
  });

  it("does not let a prefetched chat drop a gate that arrived after it", async () => {
    const root = session("root");
    const list = deferred<HarnessSession[]>();
    const { client, realtime } = makeClient([root]);
    vi.mocked(client.harness.listSessions).mockReturnValue(list.promise);
    const controller: ChatEvents = new ChatController(client);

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

  it("leaves gates settled that came and went while the chat was loading", async () => {
    const root = session("root", { status: "busy" });
    const loading = deferred<HarnessTimeline>();
    const { client, realtime } = makeClient([root]);
    vi.mocked(client.harness.timeline).mockImplementation(
      () => loading.promise,
    );
    const controller: ChatEvents = new ChatController(client);
    await controller.openWorkspace("workspace-a");
    const opening = controller.openSession("root");
    await Promise.resolve();
    const chat = { session_id: "root", workspace_id: "workspace-a" };
    const permission = { request_id: "p1", ...chat, tool: "shell" };
    const question = { request_id: "q1", ...chat, questions: [] };
    const listed = {
      ...timeline(root),
      permissions: [
        { ...permission, pattern: "ls", title: "ls", status: "pending" },
      ],
      questions: [{ ...question, status: "pending" }],
    };
    realtime.emit("harness.permission_required", permission);
    realtime.emit("harness.question_required", listed.questions[0]);
    const decision = "once";
    realtime.emit("harness.permission_required", { ...permission, decision });
    const status = "answered";
    realtime.emit("harness.question_required", { ...question, status });
    loading.resolve(listed as HarnessTimeline);
    await opening;
    expect(controller.getSnapshot()).toMatchObject({
      permissions: [],
      questions: [],
    });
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
    const controller: ChatEvents = new ChatController(client);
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

  it.each([
    { ran: "ended", listed: "busy", status: "idle", unread: true },
    { ran: "began", listed: "idle", status: "busy", unread: false },
  ] as const)(
    "knows that a subagent $ran before the list had its chat",
    async ({ listed, status, unread }) => {
      const root = session("root", { status: "busy" });
      const { client, realtime } = makeClient([root]);
      const controller: ChatEvents = new ChatController(client);
      await openRoot(controller);
      const child = () =>
        controller.getSnapshot().sessions.find(({ id }) => id === "child");
      const list = deferred<HarnessSession[]>();
      vi.mocked(client.harness.listSessions).mockReturnValueOnce(list.promise);
      const chat = { workspace_id: "workspace-a", message_id: "a1" };
      realtime.emit("harness.subtask_started", {
        ...chat,
        session_id: "root",
        part_id: "task-1",
        subtask_id: "task-1",
        child_session_id: "child",
        agent: "explore",
        description: "Look around",
      });
      realtime.emit("harness.session_status", {
        ...chat,
        session_id: "child",
        message_id: "c1",
        status,
      });
      // The server read the list before that.
      const row = session("child", { parent_id: "root", status: listed });
      list.resolve([root, row]);
      await vi.waitFor(() => {
        expect(child()).toMatchObject({ status, unread });
      });
      expect(client.harness.listSessions).toHaveBeenCalledTimes(2);

      // The next list is newer than the event.
      vi.mocked(client.harness.listSessions).mockResolvedValueOnce([root, row]);
      await controller.refresh();
      expect(child()?.status).toBe(listed);
      controller.dispose();
    },
  );

  it("reconciles the current workspace after a realtime reconnect", async () => {
    const root = session("root");
    const { client, realtime } = makeClient([root]);
    const controller: ChatEvents = new ChatController(client);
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
    const controller: ChatEvents = new ChatController(client);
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

  it("follows todos and gates of the open workspace and drops answered gates", async () => {
    const { client, realtime } = makeClient([session("root")]);
    const controller: ChatEvents = new ChatController(client);
    await openRoot(controller);
    realtime.emit("harness.todo_updated", {
      session_id: "root",
      workspace_id: "workspace-b",
      todos: [{ id: "t0", content: "Elsewhere", status: "pending" }],
    });
    expect(controller.getSnapshot().todos).toEqual([]);
    realtime.emit("harness.todo_updated", {
      session_id: "root",
      workspace_id: "workspace-a",
      todos: [{ id: "t1", content: "Write tests", status: "in_progress" }],
    });
    expect(controller.getSnapshot().todos).toMatchObject([
      { id: "t1", content: "Write tests" },
    ]);
    const gate = {
      session_id: "root",
      workspace_id: "workspace-a",
      tool: "shell",
      pattern: "ls",
      title: "List",
    };
    realtime.emit("harness.permission_required", { ...gate, request_id: "" });
    realtime.emit("harness.permission_required", { ...gate, request_id: "p1" });
    realtime.emit("harness.question_required", {
      session_id: "root",
      workspace_id: "workspace-a",
      request_id: "q1",
      questions: [{ question: "Which branch?" }],
      status: "pending",
    });
    expect(controller.getSnapshot()).toMatchObject({
      permissions: [{ request_id: "p1", status: "pending" }],
      questions: [{ request_id: "q1" }],
    });
    realtime.emit("harness.permission_required", {
      ...gate,
      request_id: "p1",
      decision: "once",
    });
    realtime.emit("harness.question_required", {
      session_id: "root",
      workspace_id: "workspace-a",
      request_id: "q1",
      questions: [],
      status: "answered",
    });
    expect(controller.getSnapshot()).toMatchObject({
      permissions: [],
      questions: [],
    });
    controller.dispose();
  });
});
