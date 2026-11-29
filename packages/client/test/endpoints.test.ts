import { describe, expect, it, vi } from "vitest";
import { clientOptions, jsonResponse } from "./support";

describe("REST endpoint wrappers", () => {

  it("uses authoritative routes and gate payloads", async () => {
    const calls: Array<{ url: string; method: string; body?: string }> = [];
    const fetch = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        calls.push({
          url: String(input),
          method: init?.method ?? "GET",
          body: init?.body as string | undefined,
        });
        return jsonResponse([]);
      },
    ) as typeof globalThis.fetch;
    const client = clientOptions().create(fetch);
    await client.auth.me();
    await client.workspaces.list("runner x");
    await client.harness.listSessions("workspace-id");
    await client.harness.resolvePermission(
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
    await client.harness.resolveQuestion("session-id", "question-id", ["yes"]);
    await client.harness.timeline("session-id");
    await client.harness.timeline("session-id", undefined, {
      limit: 40,
      before: 12,
    });
    await client.harness.timeline("session-id", undefined, { since: 7 });
    await client.harness.steer("session-id", "Use pnpm");
    await client.harness.withdraw("session-id", "steer-id");
    await client.harness.scheduleMessage("session-id", {
      prompt: "Check CI",
      send_at: "2026-11-17T08:00:00.000Z",
      model: "m-1",
    });
    await client.harness.rescheduleMessage(
      "session-id",
      "later id",
      "2026-11-18T08:00:00.000Z",
    );
    await client.harness.sendScheduledMessage("session-id", "later id");
    await client.harness.withdrawScheduledMessage("session-id", "later id");
    expect(
      calls.map(({ url, method }) => [
        url.replace("https://api.example/api/v1", ""),
        method,
      ]),
    ).toEqual([
      ["/auth/me/", "GET"],
      ["/workspaces/?runner_id=runner%20x", "GET"],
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
    expect(JSON.parse(calls[3].body!)).toEqual({ response: "once" });
    expect(JSON.parse(calls[4].body!)).toEqual({
      answers: ["yes"],
      reject: false,
    });
    expect(JSON.parse(calls[8].body!)).toEqual({ prompt: "Use pnpm" });
    expect(JSON.parse(calls[10].body!)).toEqual({
      prompt: "Check CI",
      send_at: "2026-11-17T08:00:00.000Z",
      model: "m-1",
    });
    expect(JSON.parse(calls[11].body!)).toEqual({
      send_at: "2026-11-18T08:00:00.000Z",
    });
  });

  it("manages workspaces, images and their catalogs over the webapp's REST contract", async () => {
    const calls: Array<{ url: string; method: string; body?: string }> = [];
    const fetch = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        calls.push({
          url: String(input),
          method: init?.method ?? "GET",
          body: init?.body as string | undefined,
        });
        return jsonResponse({});
      },
    ) as typeof globalThis.fetch;
    const client = clientOptions().create(fetch);
    await client.workspaces.create({
      name: "demo",
      image_id: "artifact",
      runner_id: "runner",
      qemu_vcpus: 4,
    });
    await client.workspaces.update("ws/1", { name: "renamed" });
    await client.workspaces.stop("ws/1");
    await client.workspaces.resume("ws/1");
    await client.workspaces.recreate("ws/1", "version-2");
    await client.workspaces.captureImage("ws/1", {
      captured_image_id: "image",
      message: "Added Playwright",
    });
    await client.workspaces.delete("ws/1");
    await client.runners.list();
    await client.plugins.list();
    await client.credentials.list();
    await client.images.listCaptured();
    await client.images.listDefinitions();
    await client.images.listRunnerBuilds("def 1");
    await client.images.createWorkspace("image", { name: "clone" });
    expect(
      calls.map(({ url, method }) => [
        url.replace("https://api.example/api/v1", ""),
        method,
      ]),
    ).toEqual([
      ["/workspaces/", "POST"],
      ["/workspaces/ws%2F1/", "PATCH"],
      ["/workspaces/ws%2F1/stop/", "POST"],
      ["/workspaces/ws%2F1/resume/", "POST"],
      ["/workspaces/ws%2F1/recreate/", "POST"],
      ["/workspaces/ws%2F1/image-artifacts/", "POST"],
      ["/workspaces/ws%2F1/", "DELETE"],
      ["/runners/", "GET"],
      ["/plugins/", "GET"],
      ["/credentials/", "GET"],
      ["/captured-images/", "GET"],
      ["/image-definitions/", "GET"],
      ["/image-definitions/def%201/runner-builds/", "GET"],
      ["/captured-images/image/workspaces/", "POST"],
    ]);
    expect(JSON.parse(calls[0].body!)).toEqual({
      name: "demo",
      image_artifact_id: "artifact",
      runner_id: "runner",
      qemu_vcpus: 4,
    });
    expect(JSON.parse(calls[4].body!)).toEqual({ image_id: "version-2" });
    expect(JSON.parse(calls[5].body!)).toEqual({
      captured_image_id: "image",
      message: "Added Playwright",
    });
  });

  it("manages scheduled tasks and their runs with encoded ids and the active organization", async () => {
    const calls: Array<{
      url: string;
      method: string;
      body?: string;
      organization: string | null;
    }> = [];
    const fetch = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        calls.push({
          url: String(input),
          method: init?.method ?? "GET",
          body: init?.body as string | undefined,
          organization: new Headers(init?.headers).get("X-Organization-Id"),
        });
        return init?.method === "DELETE"
          ? new Response(null, { status: 204 })
          : jsonResponse({});
      },
    ) as typeof globalThis.fetch;
    const options = clientOptions();
    const client = options.create(fetch);
    const input = {
      name: "Weekly review",
      workspace_id: "ws-1",
      prompt: "Review open pull requests",
      mode: "build" as const,
      harness_id: "native" as const,
      model: "",
      reasoning_effort: "",
      skill_ids: [],
      recurrence: "weekly" as const,
      weekdays: [0, 4],
      local_time: "09:00",
      timezone_name: "Europe/Berlin",
      enabled: true,
    };
    await client.scheduledTasks.list();
    await client.scheduledTasks.create(input);
    await client.scheduledTasks.update("task/1", { enabled: false });
    await client.scheduledTasks.run("task/1");
    await client.scheduledTasks.runs("task/1");
    options.setOrganization("org-b");
    await client.scheduledTasks.delete("task/1");
    expect(
      calls.map(({ url, method }) => [
        url.replace("https://api.example/api/v1", ""),
        method,
      ]),
    ).toEqual([
      ["/scheduled-tasks/", "GET"],
      ["/scheduled-tasks/", "POST"],
      ["/scheduled-tasks/task%2F1/", "PATCH"],
      ["/scheduled-tasks/task%2F1/run/", "POST"],
      ["/scheduled-tasks/task%2F1/runs/", "GET"],
      ["/scheduled-tasks/task%2F1/", "DELETE"],
    ]);
    expect(calls.map((call) => call.organization)).toEqual([
      "org-a",
      "org-a",
      "org-a",
      "org-a",
      "org-a",
      "org-b",
    ]);
    expect(JSON.parse(calls[1].body!)).toEqual(input);
    expect(JSON.parse(calls[2].body!)).toEqual({ enabled: false });
  });
});

describe("shared harness actions", () => {
  it("keeps engine selection, inclusive forks and lazy part details on one client", async () => {
    const fetch = vi
      .fn()
      .mockImplementation(async () => jsonResponse({ id: "answer" }));
    const client = clientOptions().create(fetch);
    const signal = new AbortController().signal;
    const input = {
      prompt: "hello",
      harness_id: "codex" as const,
      model: "chatgpt/gpt-6.1-sol",
      reasoning_effort: "ultra",
    };
    await client.harness.createSession("workspace/id", input, signal);
    expect(fetch).toHaveBeenLastCalledWith(
      "https://api.example/api/v1/workspaces/workspace%2Fid/harness/sessions/",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify(input),
        credentials: "omit",
        signal: expect.any(AbortSignal),
      }),
    );
    await client.harness.fork("session/id", {
      message_id: "answer",
    });
    expect(fetch).toHaveBeenLastCalledWith(
      "https://api.example/api/v1/harness/sessions/session%2Fid/fork",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ message_id: "answer" }),
      }),
    );
    await expect(
      client.harness.getPart("session/id", "part/id"),
    ).resolves.toEqual({ id: "answer" });
    expect(fetch.mock.lastCall?.[0]).toBe(
      "https://api.example/api/v1/harness/sessions/session%2Fid/parts/part%2Fid",
    );
  });
});

describe("mobile notification API", () => {
  it("uses the current auth, organization and proxy prefix for registration and revocation", async () => {
    const fetch = vi
      .fn()
      .mockImplementation(async (_input, init) =>
        init?.method === "DELETE"
          ? new Response(null, { status: 204 })
          : jsonResponse({}),
      );
    const client = clientOptions({
      apiBaseUrl: "https://api.example/curia/api/v1",
    }).create(fetch);
    const registration = {
      platform: "ios" as const,
      app_id: "com.opencuria.mobile",
      apns_environment: "production" as const,
      push_token: "native-token",
      notifications_enabled: true,
      live_activities_enabled: true,
    };
    await client.notifications.capabilities();
    await client.notifications.registerDevice("device/id", registration);
    await client.notifications.registerActivity(
      "device/id",
      "activity-id",
      "activity-token",
    );
    await client.notifications.activity("device/id");
    await client.notifications.unregisterDevice("device/id");
    expect(fetch.mock.calls[1]).toMatchObject([
      "https://api.example/curia/api/v1/notifications/devices/device%2Fid/",
      { method: "PUT", body: JSON.stringify(registration) },
    ]);
    expect(fetch.mock.calls[2]).toMatchObject([
      "https://api.example/curia/api/v1/notifications/devices/device%2Fid/activity/",
      {
        method: "PUT",
        body: JSON.stringify({
          activity_id: "activity-id",
          push_token: "activity-token",
        }),
      },
    ]);
    expect(fetch.mock.calls[4]?.[1]?.method).toBe("DELETE");
    expect(
      new Headers(fetch.mock.calls[1]?.[1]?.headers).get("X-Organization-Id"),
    ).toBe("org-a");
    expect(
      new Headers(fetch.mock.calls[1]?.[1]?.headers).get("Authorization"),
    ).toBe("Bearer old-access");
    client.realtime.dispose();
  });
});

describe("apps", () => {
  it("lists apps, reads manifests and signs file downloads with the session", async () => {
    const fetch = vi.fn(async (input: RequestInfo | URL) =>
      String(input).includes("/manifest/")
        ? jsonResponse({ app_id: "app 1", platform: "ios" })
        : jsonResponse([]),
    );
    const options = clientOptions();
    const client = options.create(fetch as unknown as typeof globalThis.fetch);

    await client.apps.list();
    await client.apps.manifest("app 1", "v/1", "ios");
    const request = client.apps.fileRequest("app 1", "v/1", "abc");

    expect(String(fetch.mock.calls[0]![0])).toBe(
      "https://api.example/api/v1/apps/",
    );
    expect(String(fetch.mock.calls[1]![0])).toBe(
      "https://api.example/api/v1/apps/app%201/versions/v%2F1/manifest/?platform=ios",
    );
    expect(request).toEqual({
      url: "https://api.example/api/v1/apps/app%201/versions/v%2F1/files/abc/",
      headers: {
        Authorization: "Bearer old-access",
        "X-Organization-Id": "org-a",
      },
    });
  });

  it("opens a gateway session on the server origin", async () => {
    const fetch = vi.fn(async () =>
      jsonResponse({
        path: "/ws/app-backends/app-1",
        token: "app-token",
        expires_at: "2026-11-07T12:00:00Z",
        domain: "opencuria.local",
      }),
    );
    const client = clientOptions({ wsBaseUrl: "wss://api.example/" }).create(
      fetch as unknown as typeof globalThis.fetch,
    );

    const session = await client.apps.gatewaySession("app 1");

    const [url, init] = fetch.mock.calls[0]! as unknown as [string, RequestInit];
    expect(String(url)).toBe(
      "https://api.example/api/v1/apps/app%201/gateway-session/",
    );
    expect(init.method).toBe("POST");
    expect(session).toEqual({
      url: "https://api.example/ws/app-backends/app-1",
      token: "app-token",
      expires_at: "2026-11-07T12:00:00Z",
      domain: "opencuria.local",
    });
  });
});
