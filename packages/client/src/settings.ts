import { ApiRequestError, type ApiClient } from "./api";
import { isRepeatable } from "./repeat";
import type {
  CredentialCreateInput,
  CredentialServiceCreateInput,
  CredentialUpdateInput,
  ApiKeyCreateInput,
} from "./types/credentials";
import type {
  ImageDefinitionInput,
  RunnerBuildCreateInput,
  RunnerBuildUpdateInput,
} from "./types/images";
import type { CapturedImageWorkspaceInput } from "./types/workspaces";
import type {
  ChatGptOAuthStartInput,
  ComputerUseConfig,
  SubagentConfig,
} from "./types/harness";
import type {
  ChatGptOAuthStatus,
  ProviderAccountInput,
  ProviderAccountProvider,
} from "@opencuria/chat-core/providerAccounts";
import type {
  PluginCreateIn,
  PluginUpdateIn,
} from "@opencuria/chat-core/plugins";
import type {
  DeletionMode,
  DeletionTarget,
  OperationDisposition,
  RunnerCreateInput,
  RunnerUpdateInput,
} from "./types/runners";
import type { InstanceUpdateInput } from "./types/instance";
import type {
  PasswordChangeInput,
  ProfileUpdateInput,
  WorkspacePolicyInput,
} from "./types/account";
import type {
  ScheduledTaskInput,
  ScheduledTaskPatch,
} from "@opencuria/chat-core/scheduledTasks";
import type {
  WindowsLicensingInput,
  WindowsProductKeyCreateInput,
  WindowsProductKeyUpdateInput,
} from "./types/windowsLicensing";
import { isRecord } from "@opencuria/chat-core/records";

/**
 * Run now may wait for a stopped workspace to start; the server allows two
 * minutes, and a dropped request would cancel the run.
 */
const RUN_NOW_TIMEOUT_MS = 150_000;

function errorDetail(data: unknown, fallback: string): [string, string] {
  const payload: Record<string, unknown> = isRecord(data) ? data : {};
  const { detail, code } = payload;
  return [
    typeof detail === "string" ? detail : fallback,
    typeof code === "string" ? code : "error",
  ];
}

/** Organization profile, creation and workspace policy (admins write). */
export function createOrganizationsApi(getApi: () => ApiClient) {
  return {
    get: (organizationId: string, signal?: AbortSignal) =>
      getApi().get("/organizations/{org_id}/", {
        path: { org_id: organizationId },
        signal,
      }),
    create: (name: string, signal?: AbortSignal) =>
      getApi().post("/organizations/", { body: { name }, signal }),
    updateWorkspacePolicy: (
      organizationId: string,
      input: WorkspacePolicyInput,
      signal?: AbortSignal,
    ) =>
      getApi().patch("/organizations/{org_id}/workspace-policy/", {
        path: { org_id: organizationId },
        body: input,
        signal,
      }),
  };
}

/** Windows license model, product key pool and licensed members (admins only). */
export function createWindowsLicensingApi(getApi: () => ApiClient) {
  const base = "/licensing/organizations/{org_id}/windows/" as const;
  const key = `${base}keys/{key_id}/` as const;
  const user = `${base}users/{user_id}/` as const;
  return {
    get: (organizationId: string, signal?: AbortSignal) =>
      getApi().get(base, { path: { org_id: organizationId }, signal }),
    update: (
      organizationId: string,
      input: WindowsLicensingInput,
      signal?: AbortSignal,
    ) =>
      getApi().patch(base, {
        path: { org_id: organizationId },
        body: input,
        signal,
      }),
    /** The key is sent once and never returned; only its suffix is listed. */
    addKey: (
      organizationId: string,
      input: WindowsProductKeyCreateInput,
      signal?: AbortSignal,
    ) =>
      getApi().post(`${base}keys/`, {
        path: { org_id: organizationId },
        body: input,
        signal,
      }),
    updateKey: (
      organizationId: string,
      keyId: string,
      input: WindowsProductKeyUpdateInput,
      signal?: AbortSignal,
    ) =>
      getApi().patch(key, {
        path: { org_id: organizationId, key_id: keyId },
        body: input,
        signal,
      }),
    /** Rejected (409) while workspaces hold seats of the key. */
    deleteKey: async (
      organizationId: string,
      keyId: string,
      signal?: AbortSignal,
    ) => {
      await getApi().delete(key, {
        path: { org_id: organizationId, key_id: keyId },
        signal,
      });
    },
    /** Grant or revoke a member's Windows user license. */
    setUserLicensed: (
      organizationId: string,
      userId: string,
      licensed: boolean,
      signal?: AbortSignal,
    ) => {
      // Members list their id as a string; the route takes the integer.
      const options = {
        path: { org_id: organizationId, user_id: Number(userId) },
        signal,
      };
      return licensed
        ? getApi().put(user, options)
        : getApi().delete(user, options);
    },
  };
}

/** Named provider accounts, the active selection and ChatGPT device login. */
export function createProviderAccountsApi(getApi: () => ApiClient) {
  const accounts = "/provider-config/accounts/{provider}/" as const;
  const account = `${accounts}{account_id}/` as const;
  return {
    list: (signal?: AbortSignal) =>
      getApi().get("/provider-config/accounts/", { signal }),
    create: (
      provider: ProviderAccountProvider,
      input: ProviderAccountInput,
      signal?: AbortSignal,
    ) => getApi().post(accounts, { path: { provider }, body: input, signal }),
    update: (
      provider: ProviderAccountProvider,
      accountId: string,
      input: ProviderAccountInput,
      signal?: AbortSignal,
    ) =>
      getApi().put(account, {
        path: { provider, account_id: accountId },
        body: input,
        signal,
      }),
    delete: async (
      provider: ProviderAccountProvider,
      accountId: string,
      signal?: AbortSignal,
    ) => {
      await getApi().delete(account, {
        path: { provider, account_id: accountId },
        signal,
      });
    },
    /** Use this account for new responses, or explicitly none (`null`). */
    select: async (
      provider: ProviderAccountProvider,
      accountId: string | null,
      signal?: AbortSignal,
    ) => {
      await getApi().put("/provider-config/selection/{provider}/", {
        path: { provider },
        body: { account_id: accountId },
        signal,
      });
    },
    startChatGptOAuth: (input: ChatGptOAuthStartInput, signal?: AbortSignal) =>
      getApi().post("/provider-config/providers/chatgpt/oauth/start/", {
        body: input,
        signal,
      }),
    /** Maps an expired (410) or unknown (404) flow to a status instead of throwing. */
    chatGptOAuthStatus: (flowId: string, signal?: AbortSignal) =>
      chatGptOAuthStatus(getApi(), flowId, signal),
    cancelChatGptOAuth: async (flowId: string, signal?: AbortSignal) => {
      await getApi().post("/provider-config/providers/chatgpt/oauth/cancel/", {
        body: { flow_id: flowId },
        signal,
      });
    },
  };
}

async function chatGptOAuthStatus(
  api: ApiClient,
  flowId: string,
  signal?: AbortSignal,
): Promise<ChatGptOAuthStatus> {
  const result = await api.getWithStatus(
    "/provider-config/providers/chatgpt/oauth/status/",
    { query: { flow_id: flowId }, signal },
  );
  const accountId = result.data?.account_id ?? "";
  if (result.status === 404)
    return { status: "no_flow", account_id: accountId };
  if (result.status === 410)
    return {
      status: result.data?.status === "denied" ? "denied" : "expired",
      account_id: accountId,
    };
  if (!result.ok || !result.data) {
    const [detail, code] = errorDetail(
      result.data,
      "OAuth status request failed",
    );
    throw new ApiRequestError(result.status, detail, code, result.data);
  }
  return result.data;
}

/** Organization-wide agent limits and the voice model catalog. */
export function createAgentSettingsApi(getApi: () => ApiClient) {
  return {
    getSubagentConfig: (signal?: AbortSignal) =>
      getApi().get("/subagent-config/", { signal }),
    saveSubagentConfig: (input: SubagentConfig, signal?: AbortSignal) =>
      getApi().put("/subagent-config/", { body: input, signal }),
    getComputerUseConfig: (signal?: AbortSignal) =>
      getApi().get("/computer-use-config/", { signal }),
    /** Partial updates are merged over the stored values. */
    saveComputerUseConfig: (
      input: Partial<ComputerUseConfig>,
      signal?: AbortSignal,
    ) => getApi().put("/computer-use-config/", { body: input, signal }),
    getVoiceSettings: (signal?: AbortSignal) =>
      getApi().get("/voice/config/", { signal }),
  };
}

/** Credentials, their services and OAuth grants. */
export function createCredentialsApi(getApi: () => ApiClient) {
  const credential = "/credentials/{credential_id}/" as const;
  return {
    list: (signal?: AbortSignal) => getApi().get("/credentials/", { signal }),
    create: (input: CredentialCreateInput, signal?: AbortSignal) =>
      getApi().post("/credentials/", { body: input, signal }),
    update: (
      credentialId: string,
      input: CredentialUpdateInput,
      signal?: AbortSignal,
    ) =>
      getApi().patch(credential, {
        path: { credential_id: credentialId },
        body: input,
        signal,
      }),
    delete: async (credentialId: string, signal?: AbortSignal) => {
      await getApi().delete(credential, {
        path: { credential_id: credentialId },
        signal,
      });
    },
    publicKey: (credentialId: string, signal?: AbortSignal) =>
      getApi().get(`${credential}public-key/`, {
        path: { credential_id: credentialId },
        signal,
      }),
    /** Newest uses of a website login, never its values. */
    usage: (credentialId: string, signal?: AbortSignal) =>
      getApi().get(`${credential}usage/`, {
        path: { credential_id: credentialId },
        signal,
      }),
    /** Removes the OAuth grant; workspace attachments are kept. */
    disconnectOAuth: async (credentialId: string, signal?: AbortSignal) => {
      await getApi().delete(`${credential}oauth/disconnect/`, {
        path: { credential_id: credentialId },
        signal,
      });
    },
    /** Services the active organization can create credentials for. */
    listServices: (signal?: AbortSignal) =>
      getApi().get("/credential-services/", { signal }),
  };
}

/** Organization-owned credential services and activation (admins only). */
export function createCredentialServicesApi(getApi: () => ApiClient) {
  return {
    list: (signal?: AbortSignal) =>
      getApi().get("/org-credential-services/", { signal }),
    create: (input: CredentialServiceCreateInput, signal?: AbortSignal) =>
      getApi().post("/org-credential-services/", { body: input, signal }),
    setActive: (serviceId: string, active: boolean, signal?: AbortSignal) =>
      getApi().post("/org-credential-services/{service_id}/activation/", {
        path: { service_id: serviceId },
        body: { active },
        signal,
      }),
  };
}

/**
 * The plugin catalog; edits and activation are for organization admins, and
 * so are the core capabilities (`listCore`, `setCore`). Registry search,
 * skill imports (GitHub, skills.sh, ZIP) and Claude Code plugin imports fill
 * the editor of an own plugin; skill files are stored first and saved with
 * the plugin by hash. Icons are public URLs relative to the API base. The
 * `workspace*` calls are the owner's view of the plugins inside one
 * workspace: their setup state and setting values.
 */
export function createPluginsApi(getApi: () => ApiClient) {
  const plugin = "/plugins/{plugin_id}/" as const;
  const setups = "/workspaces/{workspace_id}/plugin-setups/" as const;
  const settings = "/workspaces/{workspace_id}/plugin-settings/" as const;
  return {
    list: (signal?: AbortSignal) => getApi().get("/plugins/", { signal }),
    listCore: (signal?: AbortSignal) =>
      getApi().get("/plugins/core/", { signal }),
    setCore: (pluginId: string, enabled: boolean, signal?: AbortSignal) =>
      getApi().put("/plugins/core/{plugin_id}/", {
        path: { plugin_id: pluginId },
        body: { enabled },
        signal,
      }),
    searchRegistry: (search: string, signal?: AbortSignal) =>
      getApi().get("/plugins/registry/", { query: { search }, signal }),
    importFromRegistry: (name: string, version: string, signal?: AbortSignal) =>
      getApi().post("/plugins/registry/import/", {
        body: { name, version },
        signal,
      }),
    /** Store one skill file (base64); save it with the plugin by its hash. */
    uploadSkillFile: (contentBase64: string, signal?: AbortSignal) =>
      getApi().post("/plugins/skills/files/", {
        body: { content_base64: contentBase64 },
        signal,
      }),
    /** Skills from a GitHub link, `owner/repo` or `owner/repo/skill`. */
    importSkills: (source: string, signal?: AbortSignal) =>
      getApi().post("/plugins/skills/import/", { body: { source }, signal }),
    importSkillsZip: (contentBase64: string, signal?: AbortSignal) =>
      getApi().post("/plugins/skills/import/zip/", {
        body: { content_base64: contentBase64 },
        signal,
      }),
    /** Editor values from a Claude Code plugin on GitHub. */
    importPlugin: (source: string, signal?: AbortSignal) =>
      getApi().post("/plugins/import/", { body: { source }, signal }),
    workspaceSetups: (workspaceId: string, signal?: AbortSignal) =>
      getApi().get(setups, { path: { workspace_id: workspaceId }, signal }),
    /** Run a plugin's setup in the workspace again (in the background). */
    rerunWorkspaceSetup: (
      workspaceId: string,
      pluginId: string,
      signal?: AbortSignal,
    ) =>
      getApi().post(`${setups}{plugin_id}/run/`, {
        path: { workspace_id: workspaceId, plugin_id: pluginId },
        signal,
      }),
    workspaceSettings: (workspaceId: string, signal?: AbortSignal) =>
      getApi().get(settings, { path: { workspace_id: workspaceId }, signal }),
    setWorkspaceSettings: (
      workspaceId: string,
      pluginId: string,
      values: Record<string, string>,
      signal?: AbortSignal,
    ) =>
      getApi().put(`${settings}{plugin_id}/`, {
        path: { workspace_id: workspaceId, plugin_id: pluginId },
        body: { values },
        signal,
      }),
    /** The absolute URL of a plugin's public `icon_url` (relative to the API base). */
    iconUrl: (path: string) => `${getApi().getContext().baseUrl}${path}`,
    create: (input: PluginCreateIn, signal?: AbortSignal) =>
      getApi().post("/plugins/", { body: input, signal }),
    update: (pluginId: string, input: PluginUpdateIn, signal?: AbortSignal) =>
      getApi().patch(plugin, {
        path: { plugin_id: pluginId },
        body: input,
        signal,
      }),
    delete: async (pluginId: string, signal?: AbortSignal) => {
      await getApi().delete(plugin, { path: { plugin_id: pluginId }, signal });
    },
    setActive: (pluginId: string, active: boolean, signal?: AbortSignal) =>
      getApi().post(`${plugin}activation/`, {
        path: { plugin_id: pluginId },
        body: { active },
        signal,
      }),
  };
}

/**
 * The signed-in user's own account: name, password and signed-in devices
 * (JWT sessions only). A password change signs out every device and answers
 * with the tokens of a new session for this one; store them.
 */
export function createAccountApi(getApi: () => ApiClient) {
  return {
    updateProfile: (input: ProfileUpdateInput, signal?: AbortSignal) =>
      getApi().patch("/auth/me/", { body: input, signal }),
    changePassword: (input: PasswordChangeInput, signal?: AbortSignal) =>
      getApi().post("/auth/password/", { body: input, signal }),
    sessions: (signal?: AbortSignal) =>
      getApi().get("/auth/sessions/", { signal }),
    endSession: async (sessionId: string, signal?: AbortSignal) => {
      await getApi().delete("/auth/sessions/{session_id}/", {
        path: { session_id: sessionId },
        signal,
      });
    },
    /** Signs out every device, this one included. */
    endAllSessions: async (signal?: AbortSignal) => {
      await getApi().delete("/auth/sessions/", { signal });
    },
    /** Ends this device's session: its tokens, previews and desktop viewers. */
    logout: async (signal?: AbortSignal) => {
      await getApi().post("/auth/logout/", { signal });
    },
  };
}

/** The signed-in user's API keys (JWT sessions only). */
export function createApiKeysApi(getApi: () => ApiClient) {
  const apiKey = "/auth/api-keys/{key_id}/" as const;
  return {
    list: (signal?: AbortSignal) => getApi().get("/auth/api-keys/", { signal }),
    create: (input: ApiKeyCreateInput, signal?: AbortSignal) =>
      getApi().post("/auth/api-keys/", { body: input, signal }),
    updatePermissions: (
      keyId: string,
      permissions: string[],
      signal?: AbortSignal,
    ) =>
      getApi().patch(apiKey, {
        path: { key_id: keyId },
        body: { permissions },
        signal,
      }),
    /** Revocation is permanent; the key stays listed as revoked. */
    revoke: async (keyId: string, signal?: AbortSignal) => {
      await getApi().delete(apiKey, { path: { key_id: keyId }, signal });
    },
    permissions: (signal?: AbortSignal) =>
      getApi().get("/auth/api-key-permissions/", { signal }),
  };
}

/**
 * Apps connected to the signed-in user's account through OAuth (JWT sessions
 * only), the MCP endpoint they connect to, and the consent page's requests.
 */
export function createConnectedAppsApi(getApi: () => ApiClient) {
  const request = "/oauth/requests/{request_id}/" as const;
  return {
    list: (signal?: AbortSignal) =>
      getApi().get("/auth/connected-apps/", { signal }),
    /** Ends the app's access at once: all of its tokens stop working. */
    revoke: async (grantId: string, signal?: AbortSignal) => {
      await getApi().delete("/auth/connected-apps/{grant_id}/", {
        path: { grant_id: grantId },
        signal,
      });
    },
    consent: (requestId: string, signal?: AbortSignal) =>
      getApi().get(request, { path: { request_id: requestId }, signal }),
    /** Answers with the app's URL the browser continues at. */
    decide: (requestId: string, approve: boolean, signal?: AbortSignal) =>
      getApi().post(`${request}decision/`, {
        path: { request_id: requestId },
        body: { approve },
        signal,
      }),
  };
}

const IMAGE_DEFINITION = "/image-definitions/{definition_id}/" as const;
const RUNNER_BUILDS = `${IMAGE_DEFINITION}runner-builds/` as const;
const RUNNER_BUILD = `${RUNNER_BUILDS}{runner_id}/` as const;

/** Captured images, image definitions and their builds on runners. */
export function createImagesApi(getApi: () => ApiClient) {
  return {
    ...capturedImagesApi(getApi),
    ...imageDefinitionsApi(getApi),
    ...runnerBuildsApi(getApi),
  };
}

function capturedImagesApi(getApi: () => ApiClient) {
  return {
    listCaptured: (signal?: AbortSignal) =>
      getApi().get("/captured-images/", { signal }),
    renameCaptured: (imageId: string, name: string, signal?: AbortSignal) =>
      getApi().patch("/captured-images/{captured_image_id}/", {
        path: { captured_image_id: imageId },
        body: { name },
        signal,
      }),
    /** New workspaces always start from the latest captured version. */
    createWorkspace: (
      capturedImageId: string,
      input: CapturedImageWorkspaceInput,
      signal?: AbortSignal,
    ) =>
      getApi().post("/captured-images/{captured_image_id}/workspaces/", {
        path: { captured_image_id: capturedImageId },
        body: input,
        signal,
      }),
  };
}

function imageDefinitionsApi(getApi: () => ApiClient) {
  const definition = IMAGE_DEFINITION;
  return {
    listDefinitions: (signal?: AbortSignal) =>
      getApi().get("/image-definitions/", { signal }),
    createDefinition: (input: ImageDefinitionInput, signal?: AbortSignal) =>
      getApi().post("/image-definitions/", { body: input, signal }),
    updateDefinition: (
      definitionId: string,
      input: ImageDefinitionInput,
      signal?: AbortSignal,
    ) =>
      getApi().patch(definition, {
        path: { definition_id: definitionId },
        body: input,
        signal,
      }),
    /** The server picks a unique copy name when none is given. */
    duplicateDefinition: (
      definitionId: string,
      name?: string,
      signal?: AbortSignal,
    ) =>
      getApi().post(`${definition}duplicate/`, {
        path: { definition_id: definitionId },
        body: name ? { name } : {},
        signal,
      }),
    /** Restores a definition whose deletion failed. */
    activateDefinition: (definitionId: string, signal?: AbortSignal) =>
      getApi().post(`${definition}activate/`, {
        path: { definition_id: definitionId },
        signal,
      }),
  };
}

function runnerBuildsApi(getApi: () => ApiClient) {
  const builds = RUNNER_BUILDS;
  const build = RUNNER_BUILD;
  return {
    listRunnerBuilds: (definitionId: string, signal?: AbortSignal) =>
      getApi().get(builds, { path: { definition_id: definitionId }, signal }),
    /** Build (or retry) the definition on a runner. */
    createRunnerBuild: (
      definitionId: string,
      input: RunnerBuildCreateInput,
      signal?: AbortSignal,
    ) =>
      getApi().post(builds, {
        path: { definition_id: definitionId },
        body: input,
        signal,
      }),
    updateRunnerBuild: (
      definitionId: string,
      runnerId: string,
      input: RunnerBuildUpdateInput,
      signal?: AbortSignal,
    ) =>
      getApi().patch(build, {
        path: { definition_id: definitionId, runner_id: runnerId },
        body: input,
        signal,
      }),
    runnerBuildLog: (
      definitionId: string,
      runnerId: string,
      signal?: AbortSignal,
    ) =>
      getApi().get(`${build}log/`, {
        path: { definition_id: definitionId, runner_id: runnerId },
        signal,
      }),
  };
}

/** Runner registration, limits, metrics, storage inventory and operations. */
export function createRunnersApi(getApi: () => ApiClient) {
  const runner = "/runners/{runner_id}/" as const;
  const at = (runnerId: string) => ({ runner_id: runnerId });
  return {
    list: (signal?: AbortSignal) => getApi().get("/runners/", { signal }),
    create: (input: RunnerCreateInput, signal?: AbortSignal) =>
      getApi().post("/runners/", { body: input, signal }),
    update: (
      runnerId: string,
      input: RunnerUpdateInput,
      signal?: AbortSignal,
    ) => getApi().patch(runner, { path: at(runnerId), body: input, signal }),
    /** Brings an older runner to the server's version; it goes on by itself. */
    startUpdate: (runnerId: string, signal?: AbortSignal) =>
      getApi().post(`${runner}update/`, { path: at(runnerId), signal }),
    /** Revokes the current token and closes the runner's connection. */
    rotateToken: (runnerId: string, signal?: AbortSignal) =>
      getApi().post(`${runner}rotate-token/`, { path: at(runnerId), signal }),
    /** Refused (409) once the runner hosted a workspace. */
    remove: async (runnerId: string, signal?: AbortSignal) => {
      await getApi().delete(runner, { path: at(runnerId), signal });
    },
    /** Resolves `null` while the runner has not reported metrics yet. */
    latestMetrics: (runnerId: string, signal?: AbortSignal) =>
      getApi().get(`${runner}metrics/latest/`, { path: at(runnerId), signal }),
    metricsHistory: (runnerId: string, hours = 24, signal?: AbortSignal) =>
      getApi().get(`${runner}metrics/history/`, {
        path: at(runnerId),
        query: { hours },
        signal,
      }),
    storage: (runnerId: string, signal?: AbortSignal) =>
      getApi().get(`${runner}storage/`, { path: at(runnerId), signal }),
    refreshStorage: (runnerId: string, signal?: AbortSignal) =>
      getApi().post(`${runner}storage/refresh/`, {
        path: at(runnerId),
        signal,
      }),
    inspectOperation: (operationId: string, signal?: AbortSignal) =>
      getApi().get("/runners/operations/{operation_id}/", {
        path: { operation_id: operationId },
        signal,
      }),
    disposeOperation: (
      operationId: string,
      action: OperationDisposition,
      signal?: AbortSignal,
    ) =>
      getApi().post("/runners/operations/{operation_id}/{action}/", {
        path: { operation_id: operationId, action },
        signal,
      }),
  };
}

/** The installation itself: its version and the hint at a newer one. */
export function createInstanceApi(getApi: () => ApiClient) {
  const update = "/instance/update/" as const;
  return {
    /** What the server runs; answers without a login. */
    version: (signal?: AbortSignal) => getApi().get("/version/", { signal }),
    /** Instance admins only; asks the project once a day when that is on. */
    getUpdate: (signal?: AbortSignal) => getApi().get(update, { signal }),
    changeUpdate: (input: InstanceUpdateInput, signal?: AbortSignal) =>
      getApi().patch(update, { body: input, signal }),
  };
}

/** Deferred or forced removal of images, builds and definitions. */
export function createDeletionsApi(getApi: () => ApiClient) {
  const base = "/image-instances/deletions/" as const;
  return {
    list: (signal?: AbortSignal) => getApi().get(base, { signal }),
    /** Everything a forced deletion would remove (admins only). */
    preview: (target: DeletionTarget, signal?: AbortSignal) =>
      getApi().post(`${base}preview/`, { body: target, signal }),
    request: (
      target: DeletionTarget,
      mode: DeletionMode = "deferred",
      fingerprint = "",
      signal?: AbortSignal,
    ) =>
      getApi().post(base, { body: { ...target, mode, fingerprint }, signal }),
    cancel: (requestId: string, signal?: AbortSignal) =>
      getApi().post(`${base}{request_id}/cancel/`, {
        path: { request_id: requestId },
        signal,
      }),
  };
}

/** Skills of the plugins the user can use; edit them in their plugin. */
export function createSkillsApi(getApi: () => ApiClient) {
  return {
    list: (signal?: AbortSignal) => getApi().get("/skills/", { signal }),
  };
}

/** The signed-in user's scheduled tasks in the active organization. */
export function createScheduledTasksApi(getApi: () => ApiClient) {
  const task = "/scheduled-tasks/{task_id}/" as const;
  const at = (taskId: string) => ({ task_id: taskId });
  return {
    list: (signal?: AbortSignal) =>
      getApi().get("/scheduled-tasks/", { signal }),
    create: (input: ScheduledTaskInput, signal?: AbortSignal) =>
      getApi().post("/scheduled-tasks/", {
        body: input,
        repeat: isRepeatable(input),
        signal,
      }),
    update: (taskId: string, input: ScheduledTaskPatch, signal?: AbortSignal) =>
      getApi().patch(task, { path: at(taskId), body: input, signal }),
    delete: async (taskId: string, signal?: AbortSignal) => {
      await getApi().delete(task, { path: at(taskId), signal });
    },
    /**
     * Start a run outside the schedule; each run opens a new chat. Resolves
     * once the run starts, after a stopped workspace has resumed.
     */
    run: (taskId: string, signal?: AbortSignal) =>
      getApi().post(`${task}run/`, {
        path: at(taskId),
        signal,
        timeoutMs: RUN_NOW_TIMEOUT_MS,
      }),
    /** Recent runs, newest first. */
    runs: (taskId: string, signal?: AbortSignal) =>
      getApi().get(`${task}runs/`, { path: at(taskId), signal }),
  };
}
