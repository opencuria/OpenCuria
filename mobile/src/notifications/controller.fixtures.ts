import { vi } from "vitest";
import type { AgentActivitySnapshot } from "@opencuria/client/types/account";
import type { MobileDevice } from "@opencuria/client/types/account";
import {
  NotificationController,
  type NotificationClient,
  type PreferenceStorage,
} from "./controller";
import type { NativeNotifications } from "./native";
import type { NotificationPreferences } from "./storage";
import type { LiveActivities } from "./liveActivity.types";
import type { NotificationTarget } from "./target";
import type { ProxyRegistration, PushProxy } from "./pushProxy";

export const PROXY_URL = "https://push.example.test";
export const API_BASE_URL = "https://curia.example/api/v1";

export const deviceId = "11111111-1111-4111-8111-111111111111";
export const organizationId = "22222222-2222-4222-8222-222222222222";
export const row = {
  sessionId: "33333333-3333-4333-8333-333333333333",
  workspaceId: "44444444-4444-4444-8444-444444444444",
  title: "Build feature",
  workspaceName: "Workspace",
  phase: "running" as const,
  startedAt: new Date().toISOString(),
  finishedAt: null,
  stepsDone: null,
  stepsTotal: null,
};
export const snapshot: AgentActivitySnapshot = {
  deviceId,
  organizationId,
  activeCount: 1,
  finishedCount: 0,
  activities: [row],
  updatedAt: new Date().toISOString(),
  staleAt: null,
  dismissedAt: null,
};
/** A registered listener; any payload the test fires reaches it as it is. */
interface Listener {
  deliver(payload?: unknown): void;
}

type NotificationApi = NotificationClient["notifications"];

/** A user who turned on Live Activities only. */
export const LIVE = { liveActivities: true };
const OPTED_OUT: NotificationPreferences = {
  deviceId,
  notifications: false,
  liveActivities: false,
  liveActivityStarts: false,
};

export function setup(
  preferences: Partial<NotificationPreferences> = {},
  isNotification = false,
) {
  const listeners = new Map<string, Listener>();
  const cleanups: ReturnType<typeof vi.fn>[] = [];
  const listen = (name: string, deliver: (payload: never) => void) => {
    listeners.set(name, { deliver });
    const cleanup = vi.fn();
    cleanups.push(cleanup);
    return cleanup;
  };
  /** Calls the listener the controller registered under `name`. */
  const fire = (name: string, payload?: unknown) => {
    const listener = listeners.get(name);
    if (!listener) throw new Error(`no ${name} listener`);
    listener.deliver(payload);
  };
  const api = {
    capabilities: vi
      .fn<NotificationApi["capabilities"]>()
      .mockResolvedValue({ proxy_url: PROXY_URL, server_key: "server-key" }),
    registerDevice: vi
      .fn<NotificationApi["registerDevice"]>()
      .mockResolvedValue(registeredDevice()),
    unregisterDevice: vi
      .fn<NotificationApi["unregisterDevice"]>()
      .mockResolvedValue(undefined),
    activity: vi.fn<NotificationApi["activity"]>().mockResolvedValue(snapshot),
  } satisfies NotificationApi;
  const storage = {
    load: vi.fn<PreferenceStorage["load"]>().mockResolvedValue({
      ...OPTED_OUT,
      ...preferences,
    }),
    save: vi.fn<PreferenceStorage["save"]>().mockResolvedValue(undefined),
  };
  const native = {
    platform: "ios",
    appId: "com.opencuria.mobile.dev",
    environment: vi.fn().mockResolvedValue("sandbox"),
    available: true,
    permission: vi
      .fn<NativeNotifications["permission"]>()
      .mockResolvedValue("granted"),
    token: vi.fn().mockResolvedValue("device-token-a"),
    keys: vi.fn().mockResolvedValue({
      publicKey: "device-public",
      authSecret: "device-auth",
      activityPublicKey: "activity-public",
      activityAuthSecret: "activity-auth",
      activityKey: "device-activity-key",
    }),
    deleteKeys: vi.fn().mockResolvedValue(undefined),
    reset: vi.fn().mockResolvedValue(undefined),
    onToken: vi.fn((fn: (token: string) => void) => listen("device-token", fn)),
    onActivity: vi.fn((fn: () => void) => listen("foreground", fn)),
    onResponse: vi.fn((fn: (target: NotificationTarget) => void) =>
      listen("response", fn),
    ),
  } satisfies NativeNotifications;
  const live = {
    available: true,
    isNotification,
    startsRemotely: !isNotification,
    isAllowed: vi.fn(() => Promise.resolve(true)),
    configure: vi
      .fn<LiveActivities["configure"]>()
      .mockResolvedValue(undefined),
    show: vi.fn<LiveActivities["show"]>().mockResolvedValue(undefined),
    stop: vi.fn<LiveActivities["stop"]>().mockResolvedValue(undefined),
    onStartToken: vi.fn((fn: (token: string) => void) =>
      listen("start-token", fn),
    ),
  } satisfies LiveActivities;
  const client: NotificationClient = {
    api: { baseUrl: API_BASE_URL },
    notifications: api,
    realtime: {
      on: vi.fn((name: string, fn: (payload: never) => void) =>
        listen(name, fn),
      ),
    },
  };
  const proxy = {
    url: PROXY_URL,
    register: vi.fn((input: ProxyRegistration) =>
      Promise.resolve(
        `handle-${input.kind}-${input.token}-${input.server_key}`,
      ),
    ),
  } satisfies PushProxy;
  const controller = new NotificationController({
    client,
    organizationId,
    storage,
    native,
    activities: live,
    pushProxy: proxy,
  });
  return {
    controller,
    api,
    storage,
    native,
    live,
    proxy,
    fire,
    cleanups,
  };
}

/** What the server answers to a device registration. */
function registeredDevice(): MobileDevice {
  return {
    id: deviceId,
    notifications_enabled: false,
    live_activities_enabled: false,
  };
}
