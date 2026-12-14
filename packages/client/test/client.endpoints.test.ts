import { describe, expect, it } from "vitest";
import {
  clientOptions,
  fetchStub,
  jsonResponse,
  recordingFetch,
  requestUrl,
} from "./testUtils";

describe("REST endpoint wrappers", () => {
  it("reads the signed-in user and the runner's workspaces", async () => {
    const { fetch, calls } = recordingFetch(() => jsonResponse([]));
    const client = clientOptions().create(fetch);
    await client.auth.me();
    await client.workspaces.list("runner x");
    expect(
      calls.map(({ url, method }) => [
        url.replace("https://api.example/api/v1", ""),
        method,
      ]),
    ).toEqual([
      ["/auth/me/", "GET"],
      ["/workspaces/?runner_id=runner+x", "GET"],
    ]);
  });

  it("signs in, keeping the new tokens for the next requests", async () => {
    const tokens = { access_token: "new-access", refresh_token: "new-refresh" };
    const { fetch, calls } = recordingFetch(() => jsonResponse(tokens));
    const options = clientOptions();
    const client = options.create(fetch);
    await expect(
      client.auth.login("ada@example.com", "secret"),
    ).resolves.toEqual(tokens);
    expect(options.setTokens).toHaveBeenCalledWith(tokens);
    await client.auth.me();
    expect(calls.map(({ url }) => url)).toEqual([
      "https://api.example/api/v1/auth/login/",
      "https://api.example/api/v1/auth/me/",
    ]);
    expect(calls[0]?.body).toEqual({
      email: "ada@example.com",
      password: "secret",
    });
    expect(options.access()).toBe("new-access");
  });

  it("manages workspaces, images and their catalogs over the webapp's REST contract", async () => {
    const { fetch, calls } = recordingFetch(() => jsonResponse({}));
    const client = clientOptions().create(fetch);
    await client.workspaces.create({
      name: "demo",
      image_id: "instance",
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
      ["/workspaces/ws%2F1/image-instances/", "POST"],
      ["/workspaces/ws%2F1/", "DELETE"],
      ["/runners/", "GET"],
      ["/plugins/", "GET"],
      ["/credentials/", "GET"],
      ["/captured-images/", "GET"],
      ["/image-definitions/", "GET"],
      ["/image-definitions/def%201/runner-builds/", "GET"],
      ["/captured-images/image/workspaces/", "POST"],
    ]);
    expect(calls[0]?.body).toEqual({
      name: "demo",
      image_instance_id: "instance",
      runner_id: "runner",
      qemu_vcpus: 4,
    });
    expect(calls[4]?.body).toEqual({ image_id: "version-2" });
    expect(calls[5]?.body).toEqual({
      captured_image_id: "image",
      message: "Added Playwright",
    });
  });
});

describe("mobile notification API", () => {
  it("uses the current auth, organization and proxy prefix for registration and revocation", async () => {
    const fetch = fetchStub((_input, init) =>
      Promise.resolve(
        init?.method === "DELETE"
          ? new Response(null, { status: 204 })
          : jsonResponse({}),
      ),
    );
    const client = clientOptions({
      apiBaseUrl: "https://api.example/curia/api/v1",
    }).create(fetch);
    const registration = {
      platform: "ios" as const,
      push_handle: "proxy-handle",
      encryption_key: "BPublicKey",
      auth_secret: "auth",
      notifications_enabled: true,
      live_activities_enabled: true,
    };
    await client.notifications.capabilities();
    await client.notifications.registerDevice("device/id", registration);
    await client.notifications.activity("device/id");
    await client.notifications.unregisterDevice("device/id");
    expect(fetch.mock.calls[1]).toMatchObject([
      "https://api.example/curia/api/v1/notifications/devices/device%2Fid/",
      { method: "PUT", body: JSON.stringify(registration) },
    ]);
    expect(fetch.mock.calls[2]).toMatchObject([
      "https://api.example/curia/api/v1/notifications/devices/device%2Fid/activity/",
      { method: "GET" },
    ]);
    expect(fetch.mock.calls[3]?.[1]?.method).toBe("DELETE");
    expect(
      new Headers(fetch.mock.calls[1]?.[1]?.headers).get("X-Organization-Id"),
    ).toBe("org-a");
    expect(
      new Headers(fetch.mock.calls[1]?.[1]?.headers).get("Authorization"),
    ).toBe("Bearer old-access");
    client.realtime.dispose();
  });
});

describe("desktop viewer URL", () => {
  it("opens the KasmVNC viewer with a fresh single-use ticket", async () => {
    const calls: { method: string; url: string }[] = [];
    const fetch = fetchStub((input, init) => {
      calls.push({ method: init?.method ?? "GET", url: requestUrl(input) });
      return Promise.resolve(
        jsonResponse({ ticket: "ticket:1", expires_in: 60 }),
      );
    });
    const client = clientOptions().create(fetch);

    const url = new URL(
      await client.desktop.viewerUrl("ws-1", "/ws/desktop/ws-1/", {
        viewer_client_id: "viewer",
        intent_revision: 2,
      }),
    );

    expect(calls).toEqual([
      {
        method: "POST",
        url: "https://api.example/api/v1/workspaces/ws-1/desktop/ticket/",
      },
    ]);
    expect(url.origin + url.pathname).toBe(
      "https://api.example/ws/desktop/ws-1/",
    );
    expect(url.searchParams.get("ticket")).toBe("ticket:1");
    expect(url.searchParams.get("resize")).toBe("scale");
    expect(url.searchParams.get("intent_revision")).toBe("2");
    // The access token never appears in the viewer URL.
    expect(url.toString()).not.toContain("old-access");
  });
});
