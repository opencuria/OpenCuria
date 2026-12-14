import type {
  AgentActivitySnapshot,
  MobileDeviceRegistration,
  PushCapabilities,
} from "@opencuria/client/types/account";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type { NotificationPreferences } from "./storage";
import type { ActivityRelay, NativeNotifications, PushKeys } from "./native";
import type { LiveActivities, LiveActivityHandle } from "./liveActivity.types";
import type { NotificationTarget } from "./target";
import {
  availabilityMessage,
  PUSH_OFF,
  pushAvailability,
  PushHandles,
  type PushAvailability,
  type PushProxy,
} from "./pushProxy";

export interface NotificationState {
  ready: boolean;
  busy: boolean;
  notifications: boolean;
  liveActivities: boolean;
  permissionGranted: boolean;
  capabilities: PushCapabilities | null;
  /** Whether this server sends through the push proxy built into the app. */
  availability: PushAvailability | null;
  error: string | null;
  target: NotificationTarget | null;
}

/**
 * Who started an operation. Background syncs (start, foreground, realtime and
 * token events) leave an opt-in error visible: the permission prompt itself
 * brings the app back to the foreground, and that sync would otherwise hide
 * why the toggle turned itself off.
 */
type Origin = "background" | "user" | "opt-in";

export interface PreferenceStorage {
  load(): Promise<NotificationPreferences>;
  save(preferences: NotificationPreferences): Promise<void>;
}

/** The parts of the client a controller uses. */
export interface NotificationClient {
  api: Pick<OpenCuriaClient["api"], "baseUrl">;
  notifications: OpenCuriaClient["notifications"];
  realtime: Pick<OpenCuriaClient["realtime"], "on">;
}

/** What a controller works with: one account's organization on this device. */
export interface NotificationControllerParts {
  client: NotificationClient;
  organizationId: string;
  storage: PreferenceStorage;
  native: NativeNotifications;
  activities: LiveActivities;
  pushProxy: PushProxy;
}

/** The destinations a sync turns on; everything else is registered off. */
interface DestinationPlan {
  notifications: boolean;
  liveActivities: boolean;
}

/** Account-scoped, serialized lifecycle; stale listeners can never re-register after logout. */
export class NotificationController {
  private state: NotificationState = {
    ready: false,
    busy: false,
    notifications: false,
    liveActivities: false,
    permissionGranted: false,
    capabilities: null,
    availability: null,
    error: null,
    target: null,
  };
  private listeners = new Set<() => void>();
  private readonly handles: PushHandles;
  private destination: {
    serverKey: string;
    environment: "sandbox" | "production";
  } | null = null;
  private preferences: NotificationPreferences | null = null;
  private cleanup: (() => void)[] = [];
  private activity: LiveActivityHandle | null = null;
  // With a push-to-start token the server starts the Live Activity.
  private startToken: string | null = null;
  private deviceToken: string | null = null;
  private queue: Promise<unknown> = Promise.resolve();
  private disposed = false;
  private started = false;
  private revoking = false;
  private optInFailed = false;

  private readonly client: NotificationClient;
  private readonly organizationId: string;
  private readonly storage: PreferenceStorage;
  readonly native: NativeNotifications;
  readonly live: LiveActivities;
  readonly proxy: PushProxy;

  constructor(parts: NotificationControllerParts) {
    this.client = parts.client;
    this.organizationId = parts.organizationId;
    this.storage = parts.storage;
    this.native = parts.native;
    this.live = parts.activities;
    this.proxy = parts.pushProxy;
    this.handles = new PushHandles(parts.pushProxy);
  }

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };
  getSnapshot = (): NotificationState => this.state;

  start(): Promise<void> {
    if (this.started) return this.queue.then(() => undefined);
    this.started = true;
    return this.enqueue("background", async () => {
      this.preferences = await this.storage.load();
      if (this.disposed) return;
      this.patch({
        notifications: this.preferences.notifications,
        liveActivities: this.preferences.liveActivities,
      });
      this.cleanup.push(
        this.native.onResponse((target) => {
          if (
            !this.disposed &&
            target.deviceId === this.preferences?.deviceId &&
            target.organizationId === this.organizationId
          )
            this.patch({ target });
        }),
      );
      this.cleanup.push(
        this.native.onToken((token) => {
          if (this.isStopped() || !token || token === this.deviceToken) return;
          const replacing = this.deviceToken !== null;
          this.deviceToken = token;
          // Native getDevicePushTokenAsync also emits this event. An unchanged
          // token must never trigger another read/registration in a loop.
          if (replacing) void this.resync("background");
        }),
      );
      this.cleanup.push(
        this.native.onActivity(() => {
          void this.resync("background");
        }),
      );
      this.cleanup.push(
        this.live.onStartToken((token) => {
          if (this.isStopped() || token === this.startToken) return;
          this.startToken = token;
          void this.resync("background");
        }),
      );
      for (const event of [
        "harness.session_status",
        "harness.permission_required",
        "harness.question_required",
        "harness.conversations_changed",
      ] as const) {
        this.cleanup.push(
          this.client.realtime.on(event, () => {
            void this.resync("background");
          }),
        );
      }
      await this.synchronize(false);
      this.patch({ ready: true });
    });
  }

  /** Sync again, e.g. from the settings page's retry. */
  refresh(): Promise<void> {
    return this.resync("user");
  }

  setEnabled(
    kind: "notifications" | "liveActivities",
    enabled: boolean,
  ): Promise<void> {
    return this.enqueue("opt-in", async () => {
      if (!this.preferences) return;
      const before = this.preferences;
      const next = { ...before, [kind]: enabled };
      // Persist consent before registering a destination. A failed secure-store
      // write must never leave an enabled server binding hidden from settings.
      await this.storage.save(next);
      this.preferences = next;
      try {
        await this.synchronize(
          kind === "notifications" && enabled,
          enabled ? kind : undefined,
        );
        this.patch({
          notifications: this.preferences.notifications,
          liveActivities: this.preferences.liveActivities,
        });
      } catch (cause) {
        this.preferences = before;
        await this.storage.save(before);
        try {
          await this.synchronize(false);
        } catch {
          /* Retry on foreground. */
        }
        throw cause;
      }
    });
  }

  consumeTarget(target?: NotificationTarget): void {
    if (target && this.state.target !== target) return;
    this.patch({ target: null });
  }

  async revoke(): Promise<void> {
    this.revoking = true;
    await this.queue;
    try {
      const preferences = this.preferences ?? (await this.storage.load());
      this.preferences = preferences;
      // Revoke even if local consent is off: a response lost during an opt-in
      // or rollback must never leave a server registration behind on logout.
      await this.client.notifications.unregisterDevice(preferences.deviceId);
      this.preferences = {
        ...preferences,
        notifications: false,
        liveActivities: false,
      };
      await this.storage.save(this.preferences);
      // Pushes still in flight for this account become undecryptable.
      await this.native.deleteKeys(preferences.deviceId).catch(() => undefined);
      await this.native.relayActivities(null).catch(() => undefined);
      await this.native.reset();
      await this.endActivities();
    } catch {
      this.revoking = false;
      throw new Error(
        "Could not revoke this device's notifications. Reconnect and try again.",
      );
    }
  }

  dispose(): void {
    this.disposed = true;
    for (const dispose of this.cleanup.splice(0)) dispose();
    this.listeners.clear();
    // Do not enumerate later: a new account may already have created its card.
    const activity = this.activity;
    this.activity = null;
    void activity?.end().catch(() => undefined);
  }

  private async synchronize(
    requestPermission: boolean,
    enabling?: "notifications" | "liveActivities",
  ): Promise<void> {
    const preferences = this.preferences;
    if (!preferences || this.isStopped()) return;
    const capabilities = await this.client.notifications.capabilities();
    if (this.isStopped()) return;
    const availability = pushAvailability(capabilities, this.proxy.url);
    this.patch({ capabilities, availability });
    const permission = await this.permission(requestPermission);
    this.assertCanEnable(enabling, availability, capabilities);
    const usable = availability === "available";
    const plan = this.plan(preferences, permission && usable, usable);
    const registration = await this.deviceRegistration(
      preferences.deviceId,
      plan,
      usable ? (capabilities.server_key ?? "") : null,
    );
    if (this.isStopped()) return;
    await this.registerDevice(preferences.deviceId, registration);
    if (this.isStopped()) return;
    await this.syncActivity(preferences.deviceId, plan.liveActivities);
  }

  /** Where the native code reports this device's Live Activity. */
  private relay(deviceId: string): ActivityRelay | null {
    const destination = this.destination;
    if (!destination?.serverKey) return null;
    return {
      deviceId,
      apiBaseUrl: this.client.api.baseUrl,
      proxyUrl: this.proxy.url,
      serverKey: destination.serverKey,
      environment: destination.environment,
    };
  }

  /** What to turn on: what the user chose and this server and device allow. */
  private plan(
    preferences: NotificationPreferences,
    notificationsAllowed: boolean,
    usable: boolean,
  ): DestinationPlan {
    return {
      notifications: preferences.notifications && notificationsAllowed,
      liveActivities:
        preferences.liveActivities && this.live.available && usable,
    };
  }

  /** Whether notifications may be shown, asking the user first if requested. */
  private async permission(request: boolean): Promise<boolean> {
    const permission = this.native.available
      ? await this.native.permission(request)
      : false;
    this.patch({ permissionGranted: permission });
    if (request && !permission)
      throw new Error(
        "Allow OpenCuria notifications in your device settings to receive agent updates.",
      );
    return permission;
  }

  /** Refuses to turn on a destination this server or device cannot serve. */
  private assertCanEnable(
    enabling: "notifications" | "liveActivities" | undefined,
    availability: PushAvailability,
    capabilities: PushCapabilities,
  ): void {
    if (!enabling) return;
    const unavailable = availabilityMessage(
      availability,
      capabilities,
      this.proxy.url,
    );
    if (unavailable) throw new Error(unavailable);
    if (enabling === "liveActivities" && !this.live.available)
      throw new Error(
        "Live Activities are unavailable in this build or on this device.",
      );
  }

  /**
   * The device registration for a plan: the alert handle, encryption keys and
   * flags. `serverKey` is null when this server cannot be reached through the
   * app's push proxy.
   */
  private async deviceRegistration(
    deviceId: string,
    plan: DestinationPlan,
    serverKey: string | null,
  ): Promise<MobileDeviceRegistration> {
    const { notifications, liveActivities } = plan;
    const token = notifications ? await this.native.token() : "";
    if (notifications) this.deviceToken = token;
    const { environment, keys } = await this.pushKeys(
      deviceId,
      notifications || liveActivities,
    );
    this.destination = serverKey === null ? null : { serverKey, environment };
    const handle = notifications ? await this.handle("alert", token) : "";
    return {
      platform: this.native.platform,
      push_handle: handle,
      encryption_key: keys?.publicKey ?? "",
      auth_secret: keys?.authSecret ?? "",
      notifications_enabled: notifications,
      live_activities_enabled: liveActivities,
      ...(await this.activityRegistration(liveActivities, keys)),
    };
  }

  /**
   * With Live Activities on: the push-to-start handle, if any, and the key
   * the native code reports the shown activity with.
   */
  private async activityRegistration(
    enabled: boolean,
    keys: PushKeys | null,
  ): Promise<
    Pick<MobileDeviceRegistration, "activity_start_handle" | "activity_key">
  > {
    if (!enabled) return { activity_start_handle: "", activity_key: "" };
    return {
      activity_start_handle: this.startToken
        ? await this.handle("activity", this.startToken)
        : "",
      activity_key: keys?.activityKey ?? "",
    };
  }

  /** The push environment and encryption keys; none while nothing is on. */
  private async pushKeys(
    deviceId: string,
    reachable: boolean,
  ): Promise<{
    environment: "sandbox" | "production";
    keys: PushKeys | null;
  }> {
    if (!reachable) return { environment: "production", keys: null };
    const environment = await this.native.environment();
    return { environment, keys: await this.native.keys(deviceId) };
  }

  private async registerDevice(
    deviceId: string,
    registration: MobileDeviceRegistration,
  ): Promise<void> {
    try {
      await this.client.notifications.registerDevice(deviceId, registration);
    } catch (cause) {
      // A rejected registration may mean a stale handle; ask the proxy again.
      this.handles.clear();
      throw cause;
    }
  }

  private async syncActivity(deviceId: string, enabled: boolean) {
    if (!enabled) {
      await this.endActivities();
      await this.native.relayActivities(null);
      return;
    }
    const snapshot = await this.client.notifications.activity(deviceId);
    if (this.isStopped()) return;
    await this.reconcileActivity(snapshot);
    if (this.isStopped()) return;
    // After reconciling, so that the native code sees an activity started here.
    await this.native.relayActivities(this.relay(deviceId));
  }

  /** The proxy handle for a native token and the current server key. */
  private async handle(
    kind: "alert" | "activity",
    token: string,
  ): Promise<string> {
    const destination = this.destination;
    if (!destination?.serverKey) throw new Error(PUSH_OFF);
    return this.handles.get({
      platform: this.native.platform,
      app_id: this.native.appId,
      environment: destination.environment,
      kind,
      token,
      server_key: destination.serverKey,
    });
  }

  private async reconcileActivity(
    snapshot: AgentActivitySnapshot,
  ): Promise<void> {
    const instances = await this.live.instances();
    if (this.isStopped()) return;
    const current = await this.keepOneActivity(instances);
    // Checked-off runs keep the activity up; it ends once no row is left.
    if (!snapshot.activities.length) {
      await this.endActivities();
      return;
    }
    const activity = current ?? (await this.startActivity(snapshot));
    this.activity = activity;
    if (!activity) return;
    if (this.isStopped()) {
      await activity.end();
      return;
    }
    await activity.update(snapshot);
  }

  /**
   * The newest activity, which the native code reports to the server; ends
   * the others.
   */
  private async keepOneActivity(
    instances: LiveActivityHandle[],
  ): Promise<LiveActivityHandle | null> {
    const current = instances.at(-1) ?? null;
    for (const duplicate of instances.slice(0, -1)) await duplicate.end();
    return current;
  }

  /**
   * Without a push-to-start token (before iOS 17.2) the app starts the
   * activity, only for a run in progress and only while it is open.
   */
  private async startActivity(
    snapshot: AgentActivitySnapshot,
  ): Promise<LiveActivityHandle | null> {
    if (this.startToken || !snapshot.activeCount || !this.native.isActive())
      return null;
    return this.live.start(snapshot);
  }

  private async endActivities(): Promise<void> {
    this.activity = null;
    if (!this.live.available) return;
    for (const instance of await this.live.instances()) await instance.end();
  }

  /**
   * Disposed, or revoking for sign-out: nothing may register any more. A
   * method, not a getter, so checks after an await are not narrowed away.
   */
  private isStopped(): boolean {
    return this.disposed || this.revoking;
  }

  private resync(origin: Origin): Promise<void> {
    if (!this.preferences && this.state.error) {
      this.patch({ error: null });
      this.started = false;
      return this.start();
    }
    return this.enqueue(origin, () => this.synchronize(false));
  }

  private enqueue(
    origin: Origin,
    operation: () => Promise<void>,
  ): Promise<void> {
    const keepsError = () => origin === "background" && this.optInFailed;
    const next = this.queue
      .then(async () => {
        if (this.isStopped()) return;
        if (keepsError()) this.patch({ busy: true });
        else {
          this.optInFailed = false;
          this.patch({ busy: true, error: null });
        }
        try {
          await operation();
        } finally {
          this.patch({ busy: false, ready: true });
        }
      })
      .catch((error: unknown) => {
        if (this.disposed || keepsError()) return;
        this.optInFailed = origin === "opt-in";
        this.patch({
          error:
            error instanceof Error
              ? error.message
              : "Could not update notifications.",
        });
      });
    this.queue = next;
    return next;
  }

  private patch(update: Partial<NotificationState>): void {
    if (this.disposed) return;
    this.state = { ...this.state, ...update };
    for (const listener of this.listeners) listener();
  }
}
