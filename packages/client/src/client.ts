import { ApiClient, type ApiClientOptions } from "./api";
import { createHarnessApi } from "./harness";
import {
  createAgentSettingsApi,
  createAccountApi,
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
} from "./settings";
import { createWorkspaceFilesApi, type WorkspaceFilesApi } from "./files";
import { createGitApi, createTerminalApi } from "./workspaceTools";
import { createAppsApi } from "./apps";
import { createDesktopApi } from "./desktop";
import { createLoginsApi } from "./logins";
import { createVoiceApi } from "./voice";
import { buildDesktopViewerUrl } from "@opencuria/chat-core/desktopSurface";
import type { DesktopViewerIntent } from "@opencuria/chat-core/desktopViewer";
import { RealtimeClient, type SocketFactory } from "./realtime";
import { RealtimeFileRequests } from "./realtimeFiles";
import type {
  AgentActivitySnapshot,
  MobileDevice,
  MobileDeviceRegistration,
  PushCapabilities,
  AuthUser,
  TokenPair,
} from "./types/account";
import type { HarnessConversation } from "@opencuria/chat-core/harness";
import type {
  ImageCaptureInput,
  ImageCaptureResult,
  Workspace,
  WorkspaceCreateInput,
  WorkspaceCreateResult,
  WorkspaceRecreateResult,
  WorkspaceTask,
  WorkspaceUpdateInput,
  WorkspaceUpdateResult,
} from "./types/workspaces";

/** The REST options (cookies are always omitted) plus realtime and files. */
export interface CreateClientOptions extends Omit<
  ApiClientOptions,
  "credentials"
> {
  wsBaseUrl: string;
  socketFactory?: SocketFactory;
  fileTransferTimeoutMs?: number;
  createFileRequestId?: () => string;
}

export interface OpenCuriaClient {
  api: ApiClient;
  notifications: {
    capabilities(signal?: AbortSignal): Promise<PushCapabilities>;
    registerDevice(
      id: string,
      input: MobileDeviceRegistration,
      signal?: AbortSignal,
    ): Promise<MobileDevice>;
    unregisterDevice(id: string, signal?: AbortSignal): Promise<void>;
    activity(id: string, signal?: AbortSignal): Promise<AgentActivitySnapshot>;
  };
  auth: {
    login(email: string, password: string): Promise<TokenPair>;
    me(signal?: AbortSignal): Promise<AuthUser>;
  };
  workspaces: {
    list(runnerId?: string, signal?: AbortSignal): Promise<Workspace[]>;
    get(workspaceId: string, signal?: AbortSignal): Promise<Workspace>;
    create(
      data: WorkspaceCreateInput,
      signal?: AbortSignal,
    ): Promise<WorkspaceCreateResult>;
    update(
      workspaceId: string,
      data: WorkspaceUpdateInput,
      signal?: AbortSignal,
    ): Promise<WorkspaceUpdateResult>;
    /** Removal is queued durably, also while the runner is offline. */
    delete(workspaceId: string, signal?: AbortSignal): Promise<WorkspaceTask>;
    stop(workspaceId: string, signal?: AbortSignal): Promise<WorkspaceTask>;
    resume(workspaceId: string, signal?: AbortSignal): Promise<WorkspaceTask>;
    /** Reset (own version) or update (latest version); workspace data is lost. */
    recreate(
      workspaceId: string,
      imageId: string,
      signal?: AbortSignal,
    ): Promise<WorkspaceRecreateResult>;
    /** Capture the workspace as a new image or the next version of one. */
    captureImage(
      workspaceId: string,
      data: ImageCaptureInput,
      signal?: AbortSignal,
    ): Promise<ImageCaptureResult>;
  };
  /** Registration, QEMU limits, metrics, storage inventory and operations. */
  runners: ReturnType<typeof createRunnersApi>;
  /** The installation's version, a newer one and the check for it. */
  instance: ReturnType<typeof createInstanceApi>;
  /** The plugin catalog; edits and activation need an organization admin. */
  plugins: ReturnType<typeof createPluginsApi>;
  /** Credentials, their services and OAuth grants. */
  credentials: ReturnType<typeof createCredentialsApi>;
  /** Organization-owned credential services (admins only). */
  credentialServices: ReturnType<typeof createCredentialServicesApi>;
  /** Organization profile, creation and workspace policy. */
  organizations: ReturnType<typeof createOrganizationsApi>;
  /** Windows license model, product keys and licensed members (admins only). */
  windowsLicensing: ReturnType<typeof createWindowsLicensingApi>;
  /** Model provider accounts, selection and ChatGPT device login. */
  providerAccounts: ReturnType<typeof createProviderAccountsApi>;
  /** Subagent depth, Computer Use limits and voice models. */
  agentSettings: ReturnType<typeof createAgentSettingsApi>;
  /** The signed-in user's name, password, signed-in devices and logout. */
  account: ReturnType<typeof createAccountApi>;
  /** The signed-in user's API keys. */
  apiKeys: ReturnType<typeof createApiKeysApi>;
  /** Apps connected through OAuth, the MCP endpoint and app consent. */
  connectedApps: ReturnType<typeof createConnectedAppsApi>;
  /** Deferred or forced removal of images, builds and definitions. */
  deletions: ReturnType<typeof createDeletionsApi>;
  /** Captured images, image definitions and their builds on runners. */
  images: ReturnType<typeof createImagesApi>;
  conversations: {
    list(signal?: AbortSignal): Promise<HarnessConversation[]>;
  };
  /** The signed-in user's scheduled tasks in the active organization. */
  scheduledTasks: ReturnType<typeof createScheduledTasksApi>;
  harness: ReturnType<typeof createHarnessApi>;
  /** Expo apps agents published to the signed-in user. */
  apps: ReturnType<typeof createAppsApi>;
  /** Workspace git integration (repos, history, typed mutations, file sides). */
  git: ReturnType<typeof createGitApi>;
  /** KasmVNC desktop: viewer lease, Computer Use takeover and clipboard. */
  desktop: ReturnType<typeof createDesktopApi> & {
    /** KasmVNC client URL for a ready desktop route, with a fresh ticket. */
    viewerUrl(
      workspaceId: string,
      proxyUrl: string,
      intent?: DesktopViewerIntent,
      signal?: AbortSignal,
    ): Promise<string>;
  };
  /** Test logins of the workspace's apps and the desktop browser's login menu. */
  logins: ReturnType<typeof createLoginsApi>;
  /** Workspace PTY: REST start plus Socket.IO input/resize/close. */
  terminal: ReturnType<typeof createTerminalApi>;
  /** Personal and organization skills. */
  skills: ReturnType<typeof createSkillsApi>;
  /** Dictation: workspace voice settings and transcription. */
  voice: ReturnType<typeof createVoiceApi>;
  realtime: RealtimeClient;
  /**
   * Workspace files: signed HTTP links (stream, download, blurred preview),
   * uploads and partial reads; listing and search over Socket.IO.
   */
  files: Pick<RealtimeFileRequests, "findFiles" | "listFiles"> &
    WorkspaceFilesApi;
}

/** Create an isolated API/realtime client instance without browser storage or framework state. */
export function createClient(options: CreateClientOptions): OpenCuriaClient {
  const api = new ApiClient({ ...options, credentials: "omit" });
  const realtime = new RealtimeClient({
    wsBaseUrl: options.wsBaseUrl,
    getAccessToken: options.getAccessToken,
    getContextKey: () => {
      const context = api.getContext();
      return `${String(context.generation)}:${context.baseUrl}:${context.organizationId ?? ""}`;
    },
    onContextChange: (callback) => api.onContextChange(callback),
    refreshAccessToken: () => api.refreshAccessToken(),
    socketFactory: options.socketFactory,
  });
  const fileRequests = new RealtimeFileRequests(realtime.requestPort(), {
    timeoutMs: options.fileTransferTimeoutMs,
    createRequestId: options.createFileRequestId,
  });
  const harness = createHarnessApi(() => api);
  return {
    api,
    notifications: notificationsApi(api),
    auth: authApi(api, options.setTokens),
    workspaces: workspacesApi(api),
    ...settingsApis(() => api),
    conversations: {
      list: harness.listConversations,
    },
    harness,
    apps: createAppsApi(() => api, options.wsBaseUrl),
    git: createGitApi(() => api),
    desktop: desktopApi(api, options.wsBaseUrl),
    logins: createLoginsApi(() => api),
    terminal: createTerminalApi(() => api, realtime),
    skills: createSkillsApi(() => api),
    voice: createVoiceApi(() => api),
    realtime,
    files: {
      listFiles: fileRequests.listFiles.bind(fileRequests),
      findFiles: fileRequests.findFiles.bind(fileRequests),
      ...createWorkspaceFilesApi(() => api, options.fetch),
    },
  };
}

/** Organization settings, catalogs and admin resources. */
function settingsApis(getApi: () => ApiClient) {
  return {
    runners: createRunnersApi(getApi),
    instance: createInstanceApi(getApi),
    plugins: createPluginsApi(getApi),
    credentials: createCredentialsApi(getApi),
    credentialServices: createCredentialServicesApi(getApi),
    organizations: createOrganizationsApi(getApi),
    windowsLicensing: createWindowsLicensingApi(getApi),
    providerAccounts: createProviderAccountsApi(getApi),
    agentSettings: createAgentSettingsApi(getApi),
    account: createAccountApi(getApi),
    apiKeys: createApiKeysApi(getApi),
    connectedApps: createConnectedAppsApi(getApi),
    deletions: createDeletionsApi(getApi),
    images: createImagesApi(getApi),
    scheduledTasks: createScheduledTasksApi(getApi),
  };
}

function notificationsApi(api: ApiClient): OpenCuriaClient["notifications"] {
  return {
    capabilities: (signal) =>
      api.get("/notifications/capabilities/", { signal }),
    registerDevice: (id, input, signal) =>
      api.put("/notifications/devices/{device_id}/", {
        path: { device_id: id },
        body: input,
        signal,
      }),
    unregisterDevice: async (id, signal) => {
      await api.delete("/notifications/devices/{device_id}/", {
        path: { device_id: id },
        signal,
      });
    },
    activity: (id, signal) =>
      api.get("/notifications/devices/{device_id}/activity/", {
        path: { device_id: id },
        signal,
      }),
  };
}

function authApi(
  api: ApiClient,
  setTokens: CreateClientOptions["setTokens"],
): OpenCuriaClient["auth"] {
  return {
    async login(email, password) {
      const tokens = await api.post("/auth/login/", {
        body: { email, password },
      });
      await setTokens(tokens);
      api.notifyTokensChanged();
      return tokens;
    },
    me: (signal) => api.get("/auth/me/", { signal }),
  };
}

function workspacesApi(api: ApiClient): OpenCuriaClient["workspaces"] {
  const at = (workspaceId: string) => ({ workspace_id: workspaceId });
  return {
    list: (runnerId, signal) =>
      api.get("/workspaces/", {
        query: runnerId ? { runner_id: runnerId } : {},
        signal,
      }),
    get: (workspaceId, signal) =>
      api.get("/workspaces/{workspace_id}/", { path: at(workspaceId), signal }),
    create: (data, signal) => {
      const { image_id: imageId, ...rest } = data;
      return api.post("/workspaces/", {
        body: { ...rest, image_instance_id: imageId },
        signal,
      });
    },
    update: (workspaceId, data, signal) =>
      api.patch("/workspaces/{workspace_id}/", {
        path: at(workspaceId),
        body: data,
        signal,
      }),
    delete: (workspaceId, signal) =>
      api.delete("/workspaces/{workspace_id}/", {
        path: at(workspaceId),
        signal,
      }),
    stop: (workspaceId, signal) =>
      api.post("/workspaces/{workspace_id}/stop/", {
        path: at(workspaceId),
        signal,
      }),
    resume: (workspaceId, signal) =>
      api.post("/workspaces/{workspace_id}/resume/", {
        path: at(workspaceId),
        signal,
      }),
    recreate: (workspaceId, imageId, signal) =>
      api.post("/workspaces/{workspace_id}/recreate/", {
        path: at(workspaceId),
        body: { image_id: imageId },
        signal,
      }),
    captureImage: (workspaceId, data, signal) =>
      api.post("/workspaces/{workspace_id}/image-instances/", {
        path: at(workspaceId),
        body: data,
        signal,
      }),
  };
}

function desktopApi(
  api: ApiClient,
  wsBaseUrl: string,
): OpenCuriaClient["desktop"] {
  const desktop = createDesktopApi(() => api);
  return {
    ...desktop,
    viewerUrl: async (workspaceId, proxyUrl, intent, signal) => {
      const { ticket } = await desktop.ticket(workspaceId, signal);
      return buildDesktopViewerUrl(wsBaseUrl, proxyUrl, ticket, intent);
    },
  };
}
