import { assert, describe, expect, it, vi } from "vitest";
import { ApiRequestError } from "@opencuria/client/api";
import { ConnectionError } from "@opencuria/client/connection";
import type { HarnessSession } from "@opencuria/chat-core/harness";
import { ChatDraftStore } from "../chatDrafts";
import { ChatController } from "./chatController";
import type { ChatTurns } from "./chatTurns";
import {
  deferred,
  session,
  message,
  timeline,
  makeClient,
  openRoot,
} from "./chatController.fixtures";

describe("ChatTurns", () => {
  it("shows a follow-up at once and keeps its row through the server echo", async () => {
    const root = session("root");
    const { client } = makeClient([root]);
    vi.mocked(client.harness.timeline).mockResolvedValue(
      timeline(root, [{ ...message("u1", "user", "existing"), position: 0 }]),
    );
    const controller: ChatTurns = new ChatController(client);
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
    const prompt = shown[1];
    assert.exists(prompt);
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
    const controller: ChatTurns = new ChatController(client);
    await controller.openWorkspace("workspace-a");
    const created = deferred<HarnessSession>();
    vi.mocked(client.harness.createSession).mockImplementationOnce(
      () => created.promise,
    );
    vi.mocked(client.harness.timeline).mockImplementation((id) =>
      Promise.resolve(
        timeline(rows.get(id) ?? session(id), [
          { ...message("u1", "user", "build it"), session_id: id, position: 0 },
        ]),
      ),
    );

    const sending = controller.send("build it");

    const pending = controller.getSnapshot().messages;
    expect(controller.getSnapshot().activeSessionId).toBeNull();
    expect(pending.map((row) => row.content)).toEqual(["build it"]);
    const key = pending[0]?.client_key;
    assert.exists(key);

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
    const controller: ChatTurns = new ChatController(client);
    await openRoot(controller);

    const dropPreview = controller.previewPrompt("What is this?");
    const preview = controller.getSnapshot().messages.at(-1);
    assert.exists(preview);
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
    const controller: ChatTurns = new ChatController(client);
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
    const controller: ChatTurns = new ChatController(client);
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
    const controller: ChatTurns = new ChatController(client);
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
    // The composer, which gets the text back, says why.
    expect(controller.getSnapshot().error).toBeNull();
    controller.dispose();
  });

  it("counts a message as sent whose answer got lost once the server's copy shows", async () => {
    const root = session("root");
    const { client } = makeClient([root]);
    const { outbox } = new ChatDraftStore(null);
    const controller: ChatTurns = new ChatController(client, {
      outbox: () => outbox,
    });
    await openRoot(controller);
    vi.mocked(client.harness.timeline).mockResolvedValue(
      timeline(root, [{ ...message("u1", "user", "go on"), position: 0 }]),
    );
    vi.mocked(client.harness.send).mockImplementationOnce(async () => {
      // The app is back and reloads the chat before the request gives up.
      await controller.refresh();
      throw new ConnectionError();
    });

    await expect(controller.send("go on")).resolves.toMatchObject({
      id: "root",
    });
    expect(outbox.takeBack("root").text).toBe("");
    controller.dispose();
  });

  it("shows a message once that is sent again after no answer", async () => {
    const root = session("root");
    const { client } = makeClient([root]);
    const { outbox } = new ChatDraftStore(null);
    const controller: ChatTurns = new ChatController(client, {
      outbox: () => outbox,
    });
    await openRoot(controller);
    vi.mocked(client.harness.send).mockRejectedValueOnce(new ConnectionError());
    await expect(controller.send("go on")).rejects.toThrow(ConnectionError);
    expect(controller.getSnapshot().messages).toEqual([]);
    expect(outbox.takeBack("root").text).toBe("go on");

    // It had arrived after all; meanwhile the transcript shows it.
    vi.mocked(client.harness.timeline).mockResolvedValue(
      timeline(root, [{ ...message("u1", "user", "go on"), position: 0 }]),
    );
    await controller.refresh();
    const answered = deferred<HarnessSession>();
    vi.mocked(client.harness.send).mockReturnValueOnce(answered.promise);
    const again = controller.send("go on");
    expect(controller.getSnapshot().messages.map((row) => row.id)).toEqual([
      "u1",
    ]);
    answered.resolve(root);
    await again;
    const ids = vi
      .mocked(client.harness.send)
      .mock.calls.map(([, input]) => input.client_message_id);
    expect(ids[0]).toBe(ids[1]);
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
      timeline(rows.get("root") ?? session("root"), [original, stopped]),
    );
    const controller: ChatTurns = new ChatController(client);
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
      timeline(rows.get("root") ?? session("root"), original),
    );
    const controller: ChatTurns = new ChatController(client);
    await openRoot(controller);
    vi.mocked(client.harness.edit).mockRejectedValueOnce(
      new ApiRequestError(409, "Harness session already has an active run"),
    );

    await expect(controller.edit("u1", "edited")).rejects.toThrow("active run");
    expect(controller.getSnapshot()).toMatchObject({
      busy: false,
      error: null,
      messages: [{ id: "u1" }, { id: "a1" }],
    });
    controller.dispose();
  });
});
