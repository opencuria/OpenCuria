import type {
  AgentActivitySnapshot,
  PushCapabilities,
} from "@opencuria/client/types/account";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type { NotificationPreferences } from "./storage";
import type { NativeNotifications } from "./native";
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
  private stopToken: (() => void) | null = null;
  // The handle last registered for the current activity; it is bound to the
  // server key, so a new server key registers the same token again.
  private activityHandle = "";
  private deviceToken: string | null = null;
  private queue: Promise<unknown> = Promise.resolve();
  private disposed = false;
  private started = false;
  private revoking = false;
  private optInFailed = false;

  constructor(
    private readonly client: OpenCuriaClient,
    private readonly organizationId: string,
    private readonly storage: PreferenceStorage,
    readonly native: NativeNotifications,
    readonly live: LiveActivities,
    readonly proxy: PushProxy,
  ) {
    this.handles = new PushHandles(proxy);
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
          if (this.stopped || !token || token === this.deviceToken) return;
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
      this.preferences ??= await this.storage.load();
      if (this.preferences) {
        // Revoke even if local consent is off: a response lost during an opt-in
        // or rollback must never leave a server registration behind on logout.
        await this.client.notifications.unregisterDevice(
          this.preferences.deviceId,
        );
        this.preferences = {
          ...this.preferences,
          notifications: false,
          liveActivities: false,
        };
        await this.storage.save(this.preferences);
        // Pushes still in flight for this account become undecryptable.
        await this.native
          .deleteKeys(this.preferences.deviceId)
          .catch(() => undefined);
      }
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
    this.stopToken?.();
    this.stopToken = null;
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
    if (!preferences || this.stopped) return;
    const capabilities = await this.client.notifications.capabilities();
    if (this.stopped) return;
    const availability = pushAvailability(capabilities, this.proxy.url);
    this.patch({ capabilities, availability });
    const permission = this.native.available
      ? await this.native.permission(requestPermission)
      : false;
    this.patch({ permissionGranted: permission });
    if (requestPermission && !permission)
      throw new Error(
        "Allow OpenCuria notifications in your device settings to receive agent updates.",
      );
    const unavailable = availabilityMessage(
      availability,
      capabilities,
      this.proxy.url,
    );
    if (enabling && unavailable) throw new Error(unavailable);
    if (enabling === "liveActivities" && !this.live.available)
      throw new Error(
        "Live Activities are unavailable in this build or on this device.",
      );
    const usable = availability === "available";
    const notifications = preferences.notifications && permission && usable;
    const liveEnabled =
      preferences.liveActivities && this.live.available && usable;
    const token = notifications ? await this.native.token() : "";
    if (notifications) this.deviceToken = token;
    const environment =
      notifications || liveEnabled
        ? await this.native.environment()
        : "production";
    const keys =
      notifications || liveEnabled
        ? await this.native.keys(preferences.deviceId)
        : null;
    this.destination = usable
      ? { serverKey: capabilities.server_key ?? "", environment }
      : null;
    const handle = notifications ? await this.handle("alert", token) : "";
    if (this.stopped) return;
    try {
      await this.client.notifications.registerDevice(preferences.deviceId, {
        platform: this.native.platform,
        push_handle: handle,
        encryption_key: keys?.publicKey ?? "",
        auth_secret: keys?.authSecret ?? "",
        notifications_enabled: notifications,
        live_activities_enabled: liveEnabled,
      });
    } catch (cause) {
      // A rejected registration may mean a stale handle; ask the proxy again.
      this.handles.clear();
      throw cause;
    }
    if (this.stopped) return;
    if (!liveEnabled) {
      await this.endActivities();
      return;
    }
    const snapshot = await this.client.notifications.activity(
      preferences.deviceId,
    );
    if (this.stopped) return;
    await this.reconcileActivity(snapshot);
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
    if (this.stopped) return;
    const current =
      instances.find((item) => item.id === this.activity?.id) ??
      instances[0] ??
      null;
    for (const duplicate of instances.filter((item) => item.id !== current?.id))
      await duplicate.end();
    // Checked-off runs keep the activity up; it ends once no row is left.
    if (!snapshot.activities.length) {
      await this.endActivities();
      return;
    }
    // Only a run in progress starts one, and only while the app is open.
    const activity =
      current ??
      (snapshot.activeCount && this.native.isActive()
        ? await this.live.start(snapshot)
        : null);
    if (!activity) return;
    if (this.stopped) {
      await activity.end();
      return;
    }
    if (this.activity?.id !== activity.id) {
      this.stopToken?.();
      this.activity = activity;
      this.activityHandle = "";
      this.stopToken = activity.onToken((token) => {
        void this.enqueue("background", async () =>
          this.registerActivityToken(activity.id, token),
        );
      });
    }
    await activity.update(snapshot);
    const token = await activity.token();
    if (token) await this.registerActivityToken(activity.id, token);
  }

  private async registerActivityToken(
    id: string,
    token: string,
  ): Promise<void> {
    if (
      this.stopped ||
      !this.preferences?.liveActivities ||
      this.activity?.id !== id
    )
      return;
    const handle = await this.handle("activity", token);
    if (
      this.stopped ||
      this.activity?.id !== id ||
      handle === this.activityHandle
    )
      return;
    await this.client.notifications.registerActivity(
      this.preferences.deviceId,
      handle,
    );
    if (!this.disposed && this.activity?.id === id)
      this.activityHandle = handle;
  }

  private async endActivities(): Promise<void> {
    this.stopToken?.();
    this.stopToken = null;
    this.activity = null;
    this.activityHandle = "";
    if (!this.live.available) return;
    for (const instance of await this.live.instances()) await instance.end();
  }

  /** Disposed, or revoking for sign-out: nothing may register any more. */
  private get stopped(): boolean {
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
        if (this.stopped) return;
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
