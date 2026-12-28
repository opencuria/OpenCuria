import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiRequestError } from "@opencuria/client/api";
import { ConnectionError } from "@opencuria/client/connection";
import type {
  HarnessPermissionRequest,
  HarnessQuestionRequest,
} from "@opencuria/chat-core/harness";
import { ChatController } from "./chatController";
import {
  makeClient,
  message,
  openRoot,
  session,
  timeline,
} from "./chatController.fixtures";

/** Approvals, answers and changes of a chat, also while the server is away. */

const permission: HarnessPermissionRequest = {
  ...{ request_id: "p1", session_id: "root", workspace_id: "workspace-a" },
  ...{ tool: "bash", pattern: "rm *", title: "Run rm", status: "pending" },
  agent_name: "build",
};
const question: HarnessQuestionRequest = {
  ...{ request_id: "q1", session_id: "root", workspace_id: "workspace-a" },
  questions: [{ question: "Which color?", options: [{ label: "Red" }] }],
  ...{ agent_name: "build", status: "pending" },
};
const failed = {
  ...message("a1", "assistant", "Half an answer"),
  error: "The model did not answer",
};

const lost = () => new ConnectionError();
const refused = () => new ApiRequestError(403, "Not yours", "forbidden");

/** The chat "root", which waits for an approval and an answer. */
async function openWaitingChat() {
  const root = session("root", { status: "busy" });
  const { client, realtime, rows } = makeClient([root, session("other")]);
  vi.mocked(client.harness.timeline).mockImplementation((id) =>
    Promise.resolve(
      id === "root"
        ? timeline(rows.get(id) ?? root, [failed], [permission], [question])
        : timeline(session(id)),
    ),
  );
  const controller = new ChatController(client);
  await openRoot(controller);
  return {
    client,
    controller,
    realtime,
    shown: () => controller.getSnapshot(),
  };
}

let chat: Awaited<ReturnType<typeof openWaitingChat>>;
beforeEach(async () => {
  chat = await openWaitingChat();
  return () => {
    chat.controller.dispose();
  };
});

describe("answering what a run waits for", () => {
  it("sends an approval into the chat that asked and takes the request away", async () => {
    const { client, controller, shown } = chat;
    await controller.resolvePermission("p1", "once");
    expect(client.harness.resolvePermission).toHaveBeenCalledWith(
      "root",
      permission,
      "once",
    );
    expect(shown().permissions).toEqual([]);
    expect(shown().questions).toEqual([question]);
  });

  it("sends an answer and takes the question away", async () => {
    const { client, controller, shown } = chat;
    await controller.resolveQuestion("q1", ["Red"]);
    expect(client.harness.resolveQuestion).toHaveBeenCalledWith("root", "q1", {
      ...{ answers: ["Red"], reject: false },
    });
    expect(shown().questions).toEqual([]);
    expect(shown().permissions).toEqual([permission]);
  });

  it("keeps the requests and names the reason while the server is away", async () => {
    const { client, controller, shown } = chat;
    vi.mocked(client.harness.resolvePermission).mockRejectedValueOnce(lost());
    vi.mocked(client.harness.resolveQuestion).mockRejectedValueOnce(lost());
    await expect(controller.resolvePermission("p1", "once")).rejects.toThrow();
    expect(shown().error).toMatch(/did not answer/);
    await expect(controller.resolveQuestion("q1", [], true)).rejects.toThrow();
    expect(shown().error).toMatch(/did not answer/);
    expect(shown().permissions).toEqual([permission]);
    expect(shown().questions).toEqual([question]);

    await controller.resolvePermission("p1", "once");
    await controller.resolveQuestion("q1", [], true);
    expect(shown().permissions).toEqual([]);
    expect(shown().questions).toEqual([]);
  });

  it("sends nothing for a request that is over", async () => {
    const { client, controller } = chat;
    await controller.resolvePermission("gone", "once");
    await controller.resolveQuestion("gone", ["Red"]);
    expect(client.harness.resolvePermission).not.toHaveBeenCalled();
    expect(client.harness.resolveQuestion).not.toHaveBeenCalled();
  });
});

describe("changing a chat", () => {
  const titles = () => chat.shown().sessions.map(({ title }) => title);

  it("shows the new name once the server has it", async () => {
    const { client, controller, shown } = chat;
    vi.mocked(client.harness.rename).mockRejectedValueOnce(refused());
    await expect(controller.rename("root", "Billing")).rejects.toThrow();
    expect(shown().error).toBe("Not yours");
    expect(titles()).toEqual(["root", "other"]);
    await controller.rename("root", "Billing");
    expect(titles()).toEqual(["Billing", "other"]);
  });

  it("closes a deleted chat, and a late event does not bring it back", async () => {
    const { client, controller, realtime, shown } = chat;
    vi.mocked(client.harness.deleteSession).mockRejectedValueOnce(refused());
    await expect(controller.delete("root")).rejects.toThrow();
    expect(shown().error).toBe("Not yours");
    expect(shown().activeSessionId).toBe("root");

    await controller.delete("root");
    realtime.emit("harness.session_status", {
      ...{ workspace_id: "workspace-a", session_id: "root", status: "idle" },
    });
    expect(titles()).toEqual(["other"]);
    expect(shown().activeSessionId).toBeNull();
    expect(shown().messages).toEqual([]);
    expect(shown().permissions).toEqual([]);
  });

  it("shows a dismissed notice again when the server refuses that", async () => {
    const { client, controller, shown } = chat;
    const dismissed = () => shown().messages[0]?.notice_dismissed_at ?? null;
    vi.mocked(client.harness.dismissNotice).mockImplementationOnce(() => {
      expect(dismissed()).not.toBeNull();
      return Promise.reject(refused());
    });
    await expect(controller.dismissNotice("a1")).rejects.toThrow();
    expect(dismissed()).toBeNull();
    expect(shown().error).toBe("Not yours");
    await controller.dismissNotice("a1");
    expect(dismissed()).not.toBeNull();
  });

  it("does nothing without an open workspace", async () => {
    const { client } = makeClient();
    const controller = new ChatController(client);
    await expect(controller.rename("root", "Billing")).rejects.toThrow(
      "Open a",
    );
    await expect(controller.delete("root")).rejects.toThrow("Open a");
    await controller.stop();
    await controller.sendScheduledNow("later");
    await controller.dismissNotice("a1");
    expect(client.harness.abort).not.toHaveBeenCalled();
    expect(client.harness.sendScheduledMessage).not.toHaveBeenCalled();
    expect(client.harness.dismissNotice).not.toHaveBeenCalled();
    controller.dispose();
  });
});
