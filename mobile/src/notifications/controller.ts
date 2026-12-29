import type {
  AgentActivitySnapshot,
  MobileDeviceRegistration,
  PushCapabilities,
} from "@opencuria/client/types/account";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type { NotificationPreferences } from "./storage";
import type {
  NativeNotifications,
  NotificationPermission,
  PushKeys,
} from "./native";
import type { ActivityDestination, LiveActivities } from "./liveActivity.types";
import { withSentRun, type SentRun } from "./sentRun";
import type { NotificationTarget } from "./target";
import {
  availabilityMessage,
  PUSH_OFF,
  pushAvailability,
  PushHandles,
  type PushAvailability,
  type PushProxy,
} from "./pushProxy";

/** What the user can turn on. */
export type NotificationKind = keyof Omit<NotificationPreferences, "deviceId">;

export interface NotificationState extends Record<NotificationKind, boolean> {
  ready: boolean;
  busy: boolean;
  permission: NotificationPermission;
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
  /** `signal` ends the wait for a locked phone's keychain. */
  load(signal?: AbortSignal): Promise<NotificationPreferences>;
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
    liveActivityStarts: false,
    permission: "denied",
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
  private showsActivity = false;
  private activityRefresh: Promise<void> | null = null;
  /** The server's last state, also one that was not shown. */
  private activity: AgentActivitySnapshot | null = null;
  /** Messages on their way to the server, and how often that changed. */
  private sending = 0;
  private sendRevision = 0;
  // iOS: lets the server start the Live Activity while the app is closed.
  private startToken: string | null = null;
  private deviceToken: string | null = null;
  private queue: Promise<unknown> = Promise.resolve();
  private readonly life = new AbortController();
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
      this.preferences = await this.storage.load(this.life.signal);
      if (this.isDisposed()) return;
      this.patchPreferences(this.preferences);
      this.cleanup.push(
        this.native.onResponse((target) => {
          if (
            !this.isDisposed() &&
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
            void this.refreshActivity();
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

  setEnabled(kind: NotificationKind, enabled: boolean): Promise<void> {
    return this.enqueue("opt-in", async () => {
      if (!this.preferences) return;
      const before = this.preferences;
      const next = { ...before, [kind]: enabled };
      // Persist consent before registering a destination. A failed secure-store
      // write must never leave an enabled server binding hidden from settings.
      await this.storage.save(next);
      this.preferences = next;
      const notifies = kind === "notifications" || this.live.isNotification;
      try {
        await this.synchronize(notifies && enabled, enabled ? kind : undefined);
        this.patchPreferences(this.preferences);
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

  /**
   * Shows a run the moment its message is sent: iOS starts a Live Activity
   * only while the app is open, and the user may lock the phone right away.
   * The server's state follows once the request is through or has failed.
   */
  runSent(run: SentRun, request: Promise<unknown>): void {
    if (!this.showsActivity || !this.activity || this.isStopped()) return;
    this.sending += 1;
    this.sendRevision += 1;
    void this.live
      .show(withSentRun(this.activity, run, new Date()))
      .catch(() => undefined);
    const settle = () => {
      this.sending -= 1;
      this.sendRevision += 1;
      void this.refreshActivity();
    };
    void request.then(settle, () => {
      settle();
      // The run never began. Without a connection the refresh fails too, or
      // this controller is gone already.
      if (this.sending === 0 && this.activity)
        void this.live.show(this.activity).catch(() => undefined);
    });
  }

  consumeTarget(target?: NotificationTarget): void {
    if (target && this.state.target !== target) return;
    this.patch({ target: null });
  }

  /**
   * Ends this device's registration before the account or organization is
   * left. What the user turned on stays saved for their return.
   */
  async revoke(): Promise<void> {
    this.revoking = true;
    await this.queue;
    try {
      const { deviceId } = this.preferences ?? (await this.storage.load());
      // Revoke even if local consent is off: a response lost during an opt-in
      // or rollback must never leave a server registration behind on logout.
      await this.client.notifications.unregisterDevice(deviceId);
      // Pushes still in flight for this account become undecryptable.
      await this.native.deleteKeys(deviceId).catch(() => undefined);
      await this.live.stop(deviceId).catch(() => undefined);
      await this.native.reset();
    } catch {
      // The server may have dropped the device before the connection broke.
      this.restore();
      throw new Error(
        "Could not revoke this device's notifications. Reconnect and try again.",
      );
    }
  }

  /** The user stays signed in after all: registers this device again. */
  restore(): void {
    this.revoking = false;
    // A refresh asked for meanwhile was dropped.
    this.activityRefresh = null;
    void this.resync("background");
  }

  dispose(): void {
    this.life.abort();
    for (const dispose of this.cleanup.splice(0)) dispose();
    this.listeners.clear();
    // The Live Activity stays: the server keeps it current while the app is
    // offline or closed, and the next account's controller takes it over.
  }

  private async synchronize(
    requestPermission: boolean,
    enabling?: NotificationKind,
  ): Promise<void> {
    const preferences = this.preferences;
    if (!preferences || this.isStopped()) return;
    const capabilities = await this.client.notifications.capabilities();
    if (this.isStopped()) return;
    const availability = pushAvailability(capabilities, this.proxy.url);
    this.patch({ capabilities, availability });
    const permission = await this.permission(requestPermission);
    await this.assertCanEnable(enabling, availability, capabilities);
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

  /** What to turn on: what the user chose and this server and device allow. */
  private plan(
    preferences: NotificationPreferences,
    notificationsAllowed: boolean,
    usable: boolean,
  ): DestinationPlan {
    return {
      notifications: preferences.notifications && notificationsAllowed,
      liveActivities:
        preferences.liveActivities &&
        this.live.available &&
        (this.live.isNotification ? notificationsAllowed : usable),
    };
  }

  /** Whether notifications may be shown, asking the user first if requested. */
  private async permission(request: boolean): Promise<boolean> {
    const permission = this.native.available
      ? await this.native.permission(request)
      : "denied";
    this.patch({ permission });
    const isGranted = permission === "granted";
    if (request && !isGranted)
      throw new Error(
        "Allow OpenCuria notifications in your device settings to receive agent updates.",
      );
    return isGranted;
  }

  /** Refuses to turn on a destination this server or device cannot serve. */
  private async assertCanEnable(
    enabling: NotificationKind | undefined,
    availability: PushAvailability,
    capabilities: PushCapabilities,
  ): Promise<void> {
    if (!enabling) return;
    const unavailable = availabilityMessage(
      availability,
      capabilities,
      this.proxy.url,
    );
    if (unavailable) throw new Error(unavailable);
    if (enabling === "notifications") return;
    if (!this.live.available)
      throw new Error(
        "Live Activities are unavailable in this build or on this device.",
      );
    if (!(await this.live.isAllowed()))
      throw new Error(
        "Allow Live Activities for OpenCuria in your device settings.",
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
    const usesAlerts =
      notifications || (liveActivities && this.live.isNotification);
    const token = usesAlerts ? await this.native.token() : "";
    if (usesAlerts) this.deviceToken = token;
    const { environment, keys } = await this.pushKeys(
      deviceId,
      notifications || liveActivities,
    );
    this.destination = serverKey === null ? null : { serverKey, environment };
    const handle = usesAlerts ? await this.handle("alert", token) : "";
    return {
      platform: this.native.platform,
      push_handle: handle,
      encryption_key: keys.publicKey,
      auth_secret: keys.authSecret,
      notifications_enabled: notifications,
      live_activities_enabled: liveActivities,
      ...(await this.activityRegistration(liveActivities, keys)),
    };
  }

  /**
   * With Live Activities on: the keys to seal them for, the key the native
   * code reports the shown activity with and, only if the user wants the
   * server to start one while the app is closed, the push-to-start handle.
   */
  private async activityRegistration(
    enabled: boolean,
    keys: Required<PushKeys>,
  ): Promise<
    Pick<
      MobileDeviceRegistration,
      | "remote_start_handle"
      | "activity_key"
      | "activity_encryption_key"
      | "activity_auth_secret"
    >
  > {
    if (!enabled)
      return {
        remote_start_handle: "",
        activity_key: "",
        activity_encryption_key: "",
        activity_auth_secret: "",
      };
    return {
      remote_start_handle:
        this.startToken && this.preferences?.liveActivityStarts
          ? await this.handle("activity", this.startToken)
          : "",
      activity_key: keys.activityKey,
      activity_encryption_key: keys.activityPublicKey,
      activity_auth_secret: keys.activityAuthSecret,
    };
  }

  /** The push environment and encryption keys; none while nothing is on. */
  private async pushKeys(
    deviceId: string,
    reachable: boolean,
  ): Promise<{
    environment: "sandbox" | "production";
    keys: Required<PushKeys>;
  }> {
    const none = {
      publicKey: "",
      authSecret: "",
      activityPublicKey: "",
      activityAuthSecret: "",
      activityKey: "",
    };
    if (!reachable) return { environment: "production", keys: none };
    const environment = await this.native.environment();
    const keys = await this.native.keys(deviceId);
    return { environment, keys: { ...none, ...keys } };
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

  /** Shows the server's state, or takes the Live Activity off the screen. */
  private async syncActivity(deviceId: string, enabled: boolean) {
    const destination = enabled ? this.activityDestination(deviceId) : null;
    if (!destination) {
      this.showsActivity = false;
      await this.live.stop(deviceId);
      return;
    }
    this.showsActivity = true;
    await this.live.configure(destination);
    await this.showActivity(deviceId);
  }

  private async showActivity(deviceId: string): Promise<void> {
    const revision = this.sendRevision;
    const snapshot = await this.client.notifications.activity(deviceId);
    if (this.isStopped()) return;
    this.activity = snapshot;
    // Read before the server knew a run just sent: it would take that run off
    // the screen again. The send brings the next refresh.
    if (this.sending > 0 || revision !== this.sendRevision) return;
    await this.live.show(snapshot);
  }

  /**
   * Shows the current state after a realtime event. Events that arrive while
   * a refresh is waiting are covered by it.
   */
  private refreshActivity(): Promise<void> {
    if (!this.showsActivity) return Promise.resolve();
    this.activityRefresh ??= this.enqueue("background", async () => {
      this.activityRefresh = null;
      if (this.preferences && this.showsActivity)
        await this.showActivity(this.preferences.deviceId);
    });
    return this.activityRefresh;
  }

  /** Where the native code reports this device's Live Activity. */
  private activityDestination(deviceId: string): ActivityDestination | null {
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

  /**
   * Disposed, or revoking for sign-out: nothing may register any more. A
   * method, not a getter, so checks after an await are not narrowed away.
   */
  private isStopped(): boolean {
    return this.isDisposed() || this.revoking;
  }

  private isDisposed(): boolean {
    return this.life.signal.aborted;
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
        if (this.isDisposed() || keepsError()) return;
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

  private patchPreferences({
    notifications,
    liveActivities,
    liveActivityStarts,
  }: NotificationPreferences): void {
    this.patch({ notifications, liveActivities, liveActivityStarts });
  }

  private patch(update: Partial<NotificationState>): void {
    if (this.isDisposed()) return;
    this.state = { ...this.state, ...update };
    for (const listener of this.listeners) listener();
  }
}
