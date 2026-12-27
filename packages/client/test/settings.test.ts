import { describe, expect, it, vi } from "vitest";
import { ApiRequestError } from "../src/api";
import {
  createAccountApi,
  createAgentSettingsApi,
  createApiKeysApi,
  createConnectedAppsApi,
  createCredentialServicesApi,
  createCredentialsApi,
  createDeletionsApi,
  createImagesApi,
  createInstanceApi,
  createOrganizationsApi,
  createPluginsApi,
  createProviderAccountsApi,
  createRunnersApi,
  createScheduledTasksApi,
  createSkillsApi,
  createWindowsLicensingApi,
} from "../src/settings";
import {
  clientOptions,
  jsonResponse,
  recordingFetch as recordCalls,
  requestJson,
  requestUrl,
} from "./testUtils";

/** Every settings API over one client transport; `options` steer its context. */
function settingsApis(
  fetch: typeof globalThis.fetch,
  options = clientOptions(),
) {
  const { api } = options.create(fetch);
  const at = () => api;
  return {
    account: createAccountApi(at),
    agentSettings: createAgentSettingsApi(at),
    apiKeys: createApiKeysApi(at),
    connectedApps: createConnectedAppsApi(at),
    credentialServices: createCredentialServicesApi(at),
    credentials: createCredentialsApi(at),
    deletions: createDeletionsApi(at),
    images: createImagesApi(at),
    instance: createInstanceApi(at),
    organizations: createOrganizationsApi(at),
    plugins: createPluginsApi(at),
    providerAccounts: createProviderAccountsApi(at),
    runners: createRunnersApi(at),
    scheduledTasks: createScheduledTasksApi(at),
    skills: createSkillsApi(at),
    windowsLicensing: createWindowsLicensingApi(at),
  };
}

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

  it("manages the own account: name, password and signed-in devices", async () => {
    const fetch = recordingFetch(() => jsonResponse({}));
    const { account } = settingsApis(fetch);
    await account.updateProfile({ first_name: "Ada" });
    await account.changePassword({
      current_password: "old",
      new_password: "new-passphrase",
    });
    await account.sessions();
    await account.endSession("a/b");
    await account.endAllSessions();
    await account.logout();
    expect(calls(fetch)).toEqual([
      ["/auth/me/", "PATCH", { first_name: "Ada" }],
      [
        "/auth/password/",
        "POST",
        { current_password: "old", new_password: "new-passphrase" },
      ],
      ["/auth/sessions/", "GET", undefined],
      ["/auth/sessions/a%2Fb/", "DELETE", undefined],
      ["/auth/sessions/", "DELETE", undefined],
      ["/auth/logout/", "POST", undefined],
    ]);
  });

  it("lists and disconnects connected apps and answers app consent", async () => {
    const fetch = recordingFetch(() => jsonResponse({}));
    const { connectedApps } = settingsApis(fetch);
    await connectedApps.list();
    await connectedApps.revoke("g/1");
    await connectedApps.consent("r/1");
    await connectedApps.decide("r/1", false);
    expect(calls(fetch)).toEqual([
      ["/auth/connected-apps/", "GET", undefined],
      ["/auth/connected-apps/g%2F1/", "DELETE", undefined],
      ["/oauth/requests/r%2F1/", "GET", undefined],
      ["/oauth/requests/r%2F1/decision/", "POST", { approve: false }],
    ]);
  });

  it("manages provider accounts with encoded ids and an explicit empty selection", async () => {
    const fetch = recordingFetch(() => jsonResponse({ id: "a/b" }));
    const client = settingsApis(fetch);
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

  it("switches core capabilities and fills plugins from the MCP Registry", async () => {
    const fetch = recordingFetch(() => jsonResponse([]));
    const { plugins } = settingsApis(fetch);
    await plugins.listCore();
    await plugins.setCore("core 1", false);
    await plugins.searchRegistry("linear app");
    await plugins.importFromRegistry("app.linear/linear", "latest");
    expect(plugins.iconUrl("/plugins/icons/abc/")).toBe(
      "https://api.example/api/v1/plugins/icons/abc/",
    );
    expect(calls(fetch)).toEqual([
      ["/plugins/core/", "GET", undefined],
      ["/plugins/core/core%201/", "PUT", { enabled: false }],
      ["/plugins/registry/?search=linear+app", "GET", undefined],
      [
        "/plugins/registry/import/",
        "POST",
        { name: "app.linear/linear", version: "latest" },
      ],
    ]);
  });

  it("imports skills and Claude Code plugins and stores skill files", async () => {
    const fetch = recordingFetch(() => jsonResponse({}));
    const { plugins } = settingsApis(fetch);
    await plugins.uploadSkillFile("aGk=");
    await plugins.importSkills("anthropics/skills/pdf");
    await plugins.importSkillsZip("UEsD");
    await plugins.importPlugin("https://github.com/acme/docs");
    expect(calls(fetch)).toEqual([
      ["/plugins/skills/files/", "POST", { content_base64: "aGk=" }],
      ["/plugins/skills/import/", "POST", { source: "anthropics/skills/pdf" }],
      ["/plugins/skills/import/zip/", "POST", { content_base64: "UEsD" }],
      ["/plugins/import/", "POST", { source: "https://github.com/acme/docs" }],
    ]);
  });

  it("reads and changes plugin setups and settings of one workspace", async () => {
    const fetch = recordingFetch(() => jsonResponse([]));
    const { plugins } = settingsApis(fetch);
    await plugins.workspaceSetups("ws/1");
    await plugins.rerunWorkspaceSetup("ws/1", "p 1");
    await plugins.workspaceSettings("ws/1");
    await plugins.setWorkspaceSettings("ws/1", "p 1", { region: "eu" });
    expect(calls(fetch)).toEqual([
      ["/workspaces/ws%2F1/plugin-setups/", "GET", undefined],
      ["/workspaces/ws%2F1/plugin-setups/p%201/run/", "POST", undefined],
      ["/workspaces/ws%2F1/plugin-settings/", "GET", undefined],
      [
        "/workspaces/ws%2F1/plugin-settings/p%201/",
        "PUT",
        { values: { region: "eu" } },
      ],
    ]);
  });

  it("reports why an import failed", async () => {
    const fetch = recordingFetch(() =>
      jsonResponse({ detail: "No SKILL.md found", code: "invalid" }, 400),
    );
    const { plugins } = settingsApis(fetch);
    await expect(plugins.importSkills("acme/empty")).rejects.toMatchObject({
      status: 400,
      message: "No SKILL.md found",
    });
    await expect(
      plugins.setWorkspaceSettings("ws-1", "p1", { region: "" }),
    ).rejects.toBeInstanceOf(ApiRequestError);
  });

  it("covers credentials, services, plugins, API keys and organization policy", async () => {
    const fetch = recordingFetch(() => jsonResponse({}));
    const client = settingsApis(fetch);
    await client.credentials.create({
      service_id: "svc",
      value: "secret",
      organization_credential: true,
    });
    await client.credentials.update("c1", { name: "Renamed" });
    await client.credentials.publicKey("c1");
    await client.credentials.usage("c1");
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
      ["/credentials/c1/usage/", "GET", undefined],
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
    const client = settingsApis(fetch);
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
    const client = settingsApis(fetch);
    await expect(client.runners.latestMetrics("r1")).resolves.toBeNull();
    await client.runners.update("r1", { qemu_max_active_vcpus: null });
    await client.runners.startUpdate("r1");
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
      ["/runners/r1/update/", "POST", undefined],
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

  it("reads the installation's version and drives its update hint", async () => {
    const fetch = recordingFetch(() => jsonResponse({ version: "1.4" }));
    const client = settingsApis(fetch);
    await expect(client.instance.version()).resolves.toEqual({
      version: "1.4",
    });
    await client.instance.getUpdate();
    await client.instance.changeUpdate({ check_enabled: false });
    expect(calls(fetch)).toEqual([
      ["/version/", "GET", undefined],
      ["/instance/update/", "GET", undefined],
      ["/instance/update/", "PATCH", { check_enabled: false }],
    ]);
  });

  it("manages scheduled tasks and their runs with encoded ids and the active organization", async () => {
    const { fetch, calls } = recordCalls();
    const options = clientOptions();
    const client = settingsApis(fetch, options);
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
    expect(calls[1]?.body).toEqual(input);
    expect(calls[2]?.body).toEqual({ enabled: false });
  });

  it("creates a task again under its id until the server answers", async () => {
    vi.useFakeTimers();
    const { fetch, calls } = recordCalls(() =>
      calls.length % 2 ? new Response("", { status: 502 }) : jsonResponse({}),
    );
    const { api } = clientOptions().create(fetch);
    const tasks = createScheduledTasksApi(() => api);
    const input = {
      name: "Later",
      workspace_id: "ws-1",
      prompt: "Review",
      recurrence: "once" as const,
    };
    const created = tasks.create({ ...input, client_message_id: "m-1" });
    await vi.advanceTimersByTimeAsync(1_000);
    await expect(created).resolves.toEqual({});
    expect(calls).toHaveLength(2);
    expect(calls[1]?.body).toEqual(calls[0]?.body);
    // Without an id the server would create it twice.
    await expect(tasks.create(input)).rejects.toMatchObject({ status: 502 });
    vi.useRealTimers();
  });

  it("maps the ChatGPT login status of a lost or ended flow", async () => {
    const answers = [
      jsonResponse({ status: "pending", account_id: "" }),
      jsonResponse({ detail: "No flow" }, 404),
      jsonResponse({ status: "denied", account_id: "a1" }, 410),
      jsonResponse({ status: "expired" }, 410),
      jsonResponse({ detail: "Upstream down", code: "upstream" }, 502),
      jsonResponse(null, 500),
    ];
    const fetch = vi.fn<typeof globalThis.fetch>(() => {
      const answer = answers.shift();
      if (!answer) throw new Error("No answer left");
      return Promise.resolve(answer);
    });
    const { providerAccounts } = settingsApis(fetch);
    await expect(providerAccounts.chatGptOAuthStatus("f 1")).resolves.toEqual({
      status: "pending",
      account_id: "",
    });
    expect(requestUrl(fetch.mock.calls[0]?.[0] ?? "")).toBe(
      "https://api.example/api/v1/provider-config/providers/chatgpt/oauth/status/?flow_id=f+1",
    );
    await expect(providerAccounts.chatGptOAuthStatus("f")).resolves.toEqual({
      status: "no_flow",
      account_id: "",
    });
    await expect(providerAccounts.chatGptOAuthStatus("f")).resolves.toEqual({
      status: "denied",
      account_id: "a1",
    });
    await expect(providerAccounts.chatGptOAuthStatus("f")).resolves.toEqual({
      status: "expired",
      account_id: "",
    });
    const failure = await providerAccounts
      .chatGptOAuthStatus("f")
      .catch((error: unknown) => error);
    expect(failure).toBeInstanceOf(ApiRequestError);
    expect(failure).toMatchObject({
      status: 502,
      code: "upstream",
      message: "Upstream down",
    });
    await expect(
      providerAccounts.chatGptOAuthStatus("f"),
    ).rejects.toMatchObject({
      status: 500,
      code: "error",
      message: "OAuth status request failed",
    });
  });
});
