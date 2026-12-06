import { describe, expect, it, vi } from "vitest";
import {
  clientOptions,
  jsonResponse,
  requestJson,
  requestUrl,
} from "./testUtils";

describe("settings API", () => {
  function recordingFetch(
    respond: (url: string, init?: RequestInit) => Response = () =>
      new Response(null, { status: 204 }),
  ) {
    return vi.fn((input: RequestInfo | URL, init?: RequestInit) =>
      Promise.resolve(respond(requestUrl(input), init)),
    );
  }
  const calls = (fetch: ReturnType<typeof recordingFetch>) =>
    fetch.mock.calls.map(([input, init]) => [
      requestUrl(input).replace("https://api.example/api/v1", ""),
      init?.method ?? "GET",
      init?.body ? requestJson(init) : undefined,
    ]);

  it("manages provider accounts with encoded ids and an explicit empty selection", async () => {
    const fetch = recordingFetch(() => jsonResponse({ id: "a/b" }));
    const client = clientOptions().create(fetch);
    await client.providerAccounts.create("openrouter", {
      label: "Work",
      shared: true,
      api_key: "sk-or-1",
    });
    await client.providerAccounts.update("amazon-bedrock", "a/b", {
      label: "AWS",
      shared: false,
      auth_method: "bearer",
      bearer_token: "",
    });
    await client.providerAccounts.select("chatgpt", null);
    await client.providerAccounts.delete("claude-agent", "a/b");
    expect(calls(fetch)).toEqual([
      [
        "/provider-config/accounts/openrouter/",
        "POST",
        { label: "Work", shared: true, api_key: "sk-or-1" },
      ],
      [
        "/provider-config/accounts/amazon-bedrock/a%2Fb/",
        "PUT",
        {
          label: "AWS",
          shared: false,
          auth_method: "bearer",
          bearer_token: "",
        },
      ],
      ["/provider-config/selection/chatgpt/", "PUT", { account_id: null }],
      ["/provider-config/accounts/claude-agent/a%2Fb/", "DELETE", undefined],
    ]);
  });

  it("covers credentials, services, plugins, API keys and organization policy", async () => {
    const fetch = recordingFetch(() => jsonResponse({}));
    const client = clientOptions().create(fetch);
    await client.credentials.create({
      service_id: "svc",
      value: "secret",
      organization_credential: true,
    });
    await client.credentials.update("c1", { name: "Renamed" });
    await client.credentials.publicKey("c1");
    await client.credentials.disconnectOAuth("c1");
    await client.credentialServices.setActive("svc", false);
    await client.plugins.setActive("p1", true);
    await client.plugins.update("p1", { name: "Tools", skills: null });
    await client.apiKeys.create({
      name: "n8n",
      expires_at: "2026-12-31T23:59:00Z",
      permissions: [],
    });
    await client.apiKeys.updatePermissions("k1", ["skills:read"]);
    await client.apiKeys.revoke("k1");
    await client.organizations.updateWorkspacePolicy("org-a", {
      workspace_auto_stop_timeout_minutes: null,
      image_versions_to_keep: 3,
    });
    await client.agentSettings.saveComputerUseConfig({ max_steps: 20 });
    expect(calls(fetch)).toEqual([
      [
        "/credentials/",
        "POST",
        { service_id: "svc", value: "secret", organization_credential: true },
      ],
      ["/credentials/c1/", "PATCH", { name: "Renamed" }],
      ["/credentials/c1/public-key/", "GET", undefined],
      ["/credentials/c1/oauth/disconnect/", "DELETE", undefined],
      ["/org-credential-services/svc/activation/", "POST", { active: false }],
      ["/plugins/p1/activation/", "POST", { active: true }],
      ["/plugins/p1/", "PATCH", { name: "Tools", skills: null }],
      [
        "/auth/api-keys/",
        "POST",
        { name: "n8n", expires_at: "2026-12-31T23:59:00Z", permissions: [] },
      ],
      ["/auth/api-keys/k1/", "PATCH", { permissions: ["skills:read"] }],
      ["/auth/api-keys/k1/", "DELETE", undefined],
      [
        "/organizations/org-a/workspace-policy/",
        "PATCH",
        {
          workspace_auto_stop_timeout_minutes: null,
          image_versions_to_keep: 3,
        },
      ],
      ["/computer-use-config/", "PUT", { max_steps: 20 }],
    ]);
  });

  it("manages Windows licensing with encoded ids and write-only keys", async () => {
    const fetch = recordingFetch((_url, init) =>
      init?.method === "DELETE" && _url.includes("/keys/")
        ? new Response(null, { status: 204 })
        : jsonResponse({ mode: "per_user" }),
    );
    const client = clientOptions().create(fetch);
    await expect(client.windowsLicensing.get("org a")).resolves.toEqual({
      mode: "per_user",
    });
    await client.windowsLicensing.update("org-a", {
      mode: "per_device",
      max_running: null,
    });
    await client.windowsLicensing.addKey("org-a", {
      product_key: "AAAAA-BBBBB-CCCCC-DDDDD-EEEEE",
      label: "Office",
      seats: 5,
    });
    await client.windowsLicensing.updateKey("org-a", "k/1", { seats: 3 });
    await expect(
      client.windowsLicensing.deleteKey("org-a", "k/1"),
    ).resolves.toBeUndefined();
    await client.windowsLicensing.setUserLicensed("org-a", "7", true);
    await client.windowsLicensing.setUserLicensed("org-a", "7", false);
    const base = "/licensing/organizations/org-a/windows/";
    expect(calls(fetch)).toEqual([
      ["/licensing/organizations/org%20a/windows/", "GET", undefined],
      [base, "PATCH", { mode: "per_device", max_running: null }],
      [
        `${base}keys/`,
        "POST",
        {
          product_key: "AAAAA-BBBBB-CCCCC-DDDDD-EEEEE",
          label: "Office",
          seats: 5,
        },
      ],
      [`${base}keys/k%2F1/`, "PATCH", { seats: 3 }],
      [`${base}keys/k%2F1/`, "DELETE", undefined],
      [`${base}users/7/`, "PUT", undefined],
      [`${base}users/7/`, "DELETE", undefined],
    ]);
  });

  it("drives runners, image builds and deletions", async () => {
    const fetch = recordingFetch((url) =>
      url.endsWith("/metrics/latest/") ? jsonResponse(null) : jsonResponse({}),
    );
    const client = clientOptions().create(fetch);
    await expect(client.runners.latestMetrics("r1")).resolves.toBeNull();
    await client.runners.update("r1", { qemu_max_active_vcpus: null });
    await client.runners.rotateToken("r1");
    await client.runners.remove("r1");
    await client.runners.disposeOperation("op 1", "acknowledge_interrupted");
    await client.images.updateRunnerBuild("d1", "r1", {
      action: "rebuild",
      message: "Added Playwright",
    });
    await client.images.duplicateDefinition("d1");
    await client.deletions.request(
      { target_type: "captured_image", target_id: "img" },
      "force",
      "fp",
    );
    expect(calls(fetch)).toEqual([
      ["/runners/r1/metrics/latest/", "GET", undefined],
      ["/runners/r1/", "PATCH", { qemu_max_active_vcpus: null }],
      ["/runners/r1/rotate-token/", "POST", undefined],
      ["/runners/r1/", "DELETE", undefined],
      [
        "/runners/operations/op%201/acknowledge_interrupted/",
        "POST",
        undefined,
      ],
      [
        "/image-definitions/d1/runner-builds/r1/",
        "PATCH",
        { action: "rebuild", message: "Added Playwright" },
      ],
      ["/image-definitions/d1/duplicate/", "POST", {}],
      [
        "/image-instances/deletions/",
        "POST",
        {
          target_type: "captured_image",
          target_id: "img",
          mode: "force",
          fingerprint: "fp",
        },
      ],
    ]);
  });
});
