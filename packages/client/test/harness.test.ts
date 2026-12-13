import { describe, expect, it } from "vitest";
import { createHarnessApi } from "../src/harness";
import {
  clientOptions,
  fetchStub,
  jsonResponse,
  recordingFetch,
} from "./testUtils";

/** The harness API over a client transport. */
function harnessApi(fetch: typeof globalThis.fetch) {
  const { api } = clientOptions().create(fetch);
  return createHarnessApi(() => api);
}

/** Path and method of each recorded call, without the API base URL. */
function routes(calls: ReturnType<typeof recordingFetch>["calls"]) {
  return calls.map(({ url, method }) => [
    url.replace("https://api.example/api/v1", ""),
    method,
  ]);
}

describe("harness routes", () => {
  it("uses authoritative routes and gate payloads", async () => {
    const { fetch, calls } = recordingFetch(() => jsonResponse([]));
    const harness = harnessApi(fetch);
    await harness.listSessions("workspace-id");
    await harness.resolvePermission(
      "session-id",
      {
        request_id: "gate-id",
        session_id: "session-id",
        workspace_id: "workspace-id",
        tool: "shell",
        pattern: "",
        title: "",
      },
      "once",
    );
    await harness.resolveQuestion("session-id", "question-id", {
      answers: ["yes"],
    });
    await harness.timeline("session-id");
    await harness.timeline("session-id", undefined, {
      limit: 40,
      before: 12,
    });
    await harness.timeline("session-id", undefined, { since: 7 });
    await harness.steer("session-id", "Use pnpm");
    await harness.withdraw("session-id", "steer-id");
    await harness.scheduleMessage("session-id", {
      prompt: "Check CI",
      send_at: "2026-11-17T08:00:00.000Z",
      model: "m-1",
    });
    await harness.rescheduleMessage(
      "session-id",
      "later id",
      "2026-11-18T08:00:00.000Z",
    );
    await harness.sendScheduledMessage("session-id", "later id");
    await harness.withdrawScheduledMessage("session-id", "later id");
    expect(
      calls.map(({ url, method }) => [
        url.replace("https://api.example/api/v1", ""),
        method,
      ]),
    ).toEqual([
      ["/workspaces/workspace-id/harness/sessions/", "GET"],
      ["/harness/sessions/session-id/permissions/gate-id", "POST"],
      ["/harness/sessions/session-id/questions/question-id", "POST"],
      ["/harness/sessions/session-id/timeline", "GET"],
      ["/harness/sessions/session-id/timeline?limit=40&before=12", "GET"],
      ["/harness/sessions/session-id/timeline?since=7", "GET"],
      ["/harness/sessions/session-id/steer", "POST"],
      ["/harness/sessions/session-id/steer/steer-id", "DELETE"],
      ["/harness/sessions/session-id/scheduled-messages", "POST"],
      ["/harness/sessions/session-id/scheduled-messages/later%20id", "PATCH"],
      [
        "/harness/sessions/session-id/scheduled-messages/later%20id/send",
        "POST",
      ],
      ["/harness/sessions/session-id/scheduled-messages/later%20id", "DELETE"],
    ]);
    expect(calls[1]?.body).toEqual({ response: "once" });
    expect(calls[2]?.body).toEqual({
      answers: ["yes"],
      reject: false,
    });
    expect(calls[6]?.body).toEqual({ prompt: "Use pnpm" });
    expect(calls[8]?.body).toEqual({
      prompt: "Check CI",
      send_at: "2026-11-17T08:00:00.000Z",
      model: "m-1",
    });
    expect(calls[9]?.body).toEqual({
      send_at: "2026-11-18T08:00:00.000Z",
    });
  });

  it("keeps engine selection, inclusive forks and lazy part details on one client", async () => {
    const fetch = fetchStub(() =>
      Promise.resolve(jsonResponse({ id: "answer" })),
    );
    const harness = harnessApi(fetch);
    const signal = new AbortController().signal;
    const input = {
      prompt: "hello",
      harness_id: "codex" as const,
      model: "chatgpt/gpt-6.1-sol",
      reasoning_effort: "ultra",
    };
    await harness.createSession("workspace/id", input, signal);
    expect(fetch).toHaveBeenLastCalledWith(
      "https://api.example/api/v1/workspaces/workspace%2Fid/harness/sessions/",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify(input),
        credentials: "omit",
      }),
    );
    expect(fetch.mock.lastCall?.[1]?.signal).toBeInstanceOf(AbortSignal);
    await harness.fork("session/id", {
      message_id: "answer",
    });
    expect(fetch).toHaveBeenLastCalledWith(
      "https://api.example/api/v1/harness/sessions/session%2Fid/fork",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ message_id: "answer" }),
      }),
    );
    await expect(harness.getPart("session/id", "part/id")).resolves.toEqual({
      id: "answer",
    });
    expect(fetch.mock.lastCall?.[0]).toBe(
      "https://api.example/api/v1/harness/sessions/session%2Fid/parts/part%2Fid",
    );
  });

  it("edits sessions, messages and notices of a chat", async () => {
    const { fetch, calls } = recordingFetch(() => jsonResponse({}));
    const harness = harnessApi(fetch);
    await harness.listConversations();
    await harness.rename("s/1", "Plan");
    await harness.patchSession("s/1", { title: "Again" });
    await harness.setMode("s/1", "plan");
    await harness.markRead("s/1");
    await harness.markUnread("s/1");
    await harness.send("s/1", { prompt: "go" });
    await harness.listTodos("s/1");
    await harness.abort("s/1");
    await harness.edit("s/1", "m/1", { prompt: "better" });
    await harness.dismissNotice("s/1", "m/1");
    await harness.resolveQuestion("s/1", "q", { answers: [], reject: true });
    await harness.deleteSession("s/1");
    expect(routes(calls)).toEqual([
      ["/harness/conversations/", "GET"],
      ["/harness/sessions/s%2F1", "PATCH"],
      ["/harness/sessions/s%2F1", "PATCH"],
      ["/harness/sessions/s%2F1/mode", "PATCH"],
      ["/harness/sessions/s%2F1/read", "POST"],
      ["/harness/sessions/s%2F1/unread", "POST"],
      ["/harness/sessions/s%2F1/message", "POST"],
      ["/harness/sessions/s%2F1/todos", "GET"],
      ["/harness/sessions/s%2F1/abort", "POST"],
      ["/harness/sessions/s%2F1/messages/m%2F1/edit", "POST"],
      ["/harness/sessions/s%2F1/messages/m%2F1/notice-dismiss", "POST"],
      ["/harness/sessions/s%2F1/questions/q", "POST"],
      ["/harness/sessions/s%2F1", "DELETE"],
    ]);
    expect(calls.map((call) => call.body)).toEqual([
      undefined,
      { title: "Plan" },
      { title: "Again" },
      { mode: "plan" },
      undefined,
      undefined,
      { prompt: "go" },
      undefined,
      undefined,
      { prompt: "better" },
      undefined,
      { answers: [], reject: true },
      undefined,
    ]);
  });

  it("reads engines and models and saves model choices", async () => {
    const { fetch, calls } = recordingFetch(() => jsonResponse({}));
    const harness = harnessApi(fetch);
    await harness.listEngines();
    await harness.listEngineModels("claude/agent");
    await harness.listAgentConfigs();
    await harness.saveAgentConfigs([]);
    await harness.listRecentModels();
    await harness.saveRecentModel("m-1");
    await harness.saveRecentModel("m-2", "high", undefined, {
      harness_id: "codex",
      mode: "plan",
    });
    await harness.getDefaultConfig();
    await harness.saveDefaultConfig({ small_model: "m-3" });
    expect(routes(calls)).toEqual([
      ["/harness/engines/", "GET"],
      ["/harness/engines/claude%2Fagent/models/", "GET"],
      ["/agent-configs/", "GET"],
      ["/agent-configs/", "PUT"],
      ["/recent-models/", "GET"],
      ["/recent-models/", "PUT"],
      ["/recent-models/", "PUT"],
      ["/provider-config/", "GET"],
      ["/provider-config/", "PUT"],
    ]);
    expect(calls[3]?.body).toEqual({ configs: [] });
    expect(calls[5]?.body).toEqual({ model: "m-1", effort: "" });
    expect(calls[6]?.body).toEqual({
      model: "m-2",
      effort: "high",
      harness_id: "codex",
      mode: "plan",
    });
  });

  it("rejects when the server refuses a gate answer", async () => {
    const harness = harnessApi(
      fetchStub(() =>
        Promise.resolve(
          jsonResponse({ detail: "Gate expired", code: "gone" }, 410),
        ),
      ),
    );
    await expect(
      harness.resolveQuestion("s", "q", { answers: ["yes"] }),
    ).rejects.toMatchObject({ status: 410, code: "gone" });
  });
});
