import { describe, expect, it, vi } from "vitest";
import type { HarnessSession } from "@opencuria/chat-core/harness";
import { ChatController } from "./chatController";
import type { ChatControllerOptions } from "./chatStore";
import type { ChatTurns } from "./chatTurns";
import {
  deferred,
  makeClient,
  openRoot,
  session,
} from "./chatController.fixtures";

describe("ChatTurns", () => {
  it("creates a separate chat while keeping the previous session running", async () => {
    const root = session("root", { status: "busy" });
    const { client } = makeClient([root]);
    const controller: ChatTurns = new ChatController(client);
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

  it("reports every change of the open chat that no navigation asked for", async () => {
    const root = session("root");
    const { client } = makeClient([root]);
    const onMoved = vi.fn();
    const controller = new ChatController(client, { onMoved });
    await openRoot(controller);
    await controller.newChat("workspace-a");
    expect(onMoved).not.toHaveBeenCalled();

    const created = await controller.send("another task");
    vi.mocked(client.harness.fork).mockResolvedValueOnce(session("copy"));
    await controller.fork();
    await controller.delete("copy");
    await controller.openSession("root");
    vi.mocked(client.harness.listSessions).mockResolvedValueOnce([created]);
    await controller.refresh();
    expect(controller.getSnapshot().activeSessionId).toBeNull();
    expect(onMoved.mock.calls).toEqual([
      [null, created.id],
      [created.id, "copy"],
      ["copy", null],
      ["root", null],
    ]);
    controller.dispose();
  });

  it("lists a new chat without opening it once the user is in another one", async () => {
    const { client, rows } = makeClient([session("root")]);
    const controller: ChatTurns = new ChatController(client);
    await openRoot(controller);
    await controller.newChat("workspace-a");
    const created = deferred<HarnessSession>();
    vi.mocked(client.harness.createSession).mockReturnValueOnce(
      created.promise,
    );
    const sending = controller.send("another task");
    await controller.openSession("root");
    vi.mocked(client.harness.timeline).mockClear();
    const late = session("late", { status: "busy" });
    rows.set("late", late);
    created.resolve(late);

    await expect(sending).resolves.toEqual(late);
    const shown = controller.getSnapshot();
    expect(shown.activeSessionId).toBe("root");
    expect(shown.sessions.map((row) => row.id)).toContain("late");
    expect(client.harness.timeline).not.toHaveBeenCalled();

    // Opened later, it shows the message at once.
    const opening = controller.openSession("late");
    expect(controller.getSnapshot().messages.map((row) => row.content)).toEqual(
      ["another task"],
    );
    await opening;
    controller.dispose();
  });

  it("stays on the empty new chat the user asked for meanwhile", async () => {
    const { client } = makeClient([session("root")]);
    const controller: ChatTurns = new ChatController(client);
    await controller.openWorkspace("workspace-a");
    const created = await controller.send("first task", {
      mayOpen: () => false,
    });
    expect(controller.getSnapshot()).toMatchObject({
      activeSessionId: null,
      messages: [],
    });
    expect(controller.getSnapshot().sessions).toContainEqual(created);
    controller.dispose();
  });

  it("lists a forked chat without opening it once the user is in another one", async () => {
    const { client } = makeClient([session("root"), session("other")]);
    const controller: ChatTurns = new ChatController(client);
    await openRoot(controller);
    const copied = deferred<HarnessSession>();
    vi.mocked(client.harness.fork).mockReturnValueOnce(copied.promise);
    const forking = controller.fork();
    await controller.openSession("other");
    copied.resolve(session("copy"));

    await expect(forking).resolves.toMatchObject({ id: "copy" });
    expect(controller.getSnapshot().activeSessionId).toBe("other");
    expect(controller.getSnapshot().sessions.map((row) => row.id)).toContain(
      "copy",
    );
    controller.dispose();
  });

  it("preserves the running chat when creating another chat is forbidden", async () => {
    const root = session("root", { status: "busy" });
    const { client } = makeClient([root]);
    const controller: ChatTurns = new ChatController(client);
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
      error: null,
    });
    expect(client.harness.abort).not.toHaveBeenCalled();
    controller.dispose();
  });

  it("announces each run with its request while it is on its way", async () => {
    const root = session("root", { title: "Existing chat" });
    const { client } = makeClient([root]);
    const onRunSent = vi.fn<NonNullable<ChatControllerOptions["onRunSent"]>>();
    const controller: ChatTurns = new ChatController(client, { onRunSent });
    await openRoot(controller);
    const sent = controller.send("follow-up");
    expect(onRunSent).toHaveBeenLastCalledWith(
      {
        sessionId: "root",
        workspaceId: "workspace-a",
        title: "Existing chat",
      },
      expect.any(Promise),
    );
    await expect(onRunSent.mock.lastCall?.[1]).resolves.toEqual(await sent);

    await controller.newChat("workspace-a");
    vi.mocked(client.harness.createSession).mockRejectedValueOnce(
      new Error("Forbidden"),
    );
    await expect(controller.send("another task")).rejects.toThrow("Forbidden");
    expect(onRunSent).toHaveBeenLastCalledWith(
      { sessionId: null, workspaceId: "workspace-a", title: "another task" },
      expect.any(Promise),
    );
    await expect(onRunSent.mock.lastCall?.[1]).rejects.toThrow("Forbidden");
    expect(onRunSent).toHaveBeenCalledTimes(2);
    controller.dispose();
  });

  it("resumes Codex and permits same-provider send/edit while rejecting engine or provider changes", async () => {
    const root = session("root", {
      harness_id: "codex",
      model: "chatgpt/gpt-6.1-sol",
      reasoning_effort: "low",
    });
    const { client } = makeClient([root]);
    const controller: ChatTurns = new ChatController(client);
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
});
