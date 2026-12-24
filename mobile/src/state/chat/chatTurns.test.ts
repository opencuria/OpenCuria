import { describe, expect, it, vi } from "vitest";
import { ChatController } from "./chatController";
import type { ChatControllerOptions } from "./chatStore";
import type { ChatTurns } from "./chatTurns";
import { session, makeClient, openRoot } from "./chatController.fixtures";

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
      error: "Forbidden",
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
