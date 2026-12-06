import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { Platform } from "react-native";
import Constants from "expo-constants";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type { PublishedApp } from "@opencuria/client/types/apps";
import { showToast, type ToastOptions } from "../ui/toast";
import { useLatest } from "../ui/useLatest";
import { errorText } from "../workspaces/workspaceOperations";
import { AppIconCache, appIconSource } from "./appIcons";
import { AppInstaller, type InstalledApp } from "./appInstaller";
import {
  appRows,
  sdkMajor,
  type AppPlatform,
  type AppRow,
} from "./appPresentation";
import {
  clearAppRuntimeData,
  isAppRuntimeAvailable,
  openInstalledApp,
  type AppGatewayLaunch,
} from "./appRuntime";
import { createExpoAppFileSystem } from "./appStorage";

/** The client calls the apps make: their list, files, routes and runs. */
export interface AppsClient {
  apps: Pick<
    OpenCuriaClient["apps"],
    "list" | "manifest" | "fileRequest" | "delete" | "gatewaySession"
  >;
  realtime: Pick<OpenCuriaClient["realtime"], "on" | "onReconnect">;
}

let sharedInstaller: AppInstaller | null = null;
let sharedIcons: AppIconCache | null = null;

/** One installer per process: it serializes installs and owns the registry. */
export function appInstaller(): AppInstaller {
  sharedInstaller ??= new AppInstaller(createExpoAppFileSystem());
  return sharedInstaller;
}

function appIconCache(): AppIconCache {
  sharedIcons ??= new AppIconCache();
  return sharedIcons;
}

export interface AppsState {
  rows: AppRow[];
  /** The server's list has been fetched once for this account. */
  loaded: boolean;
  loading: boolean;
  error: string | null;
  /** Download progress (0–1) of apps being installed or updated. */
  progress: Readonly<Record<string, number>>;
  /** Whether this build can run apps at all. */
  supported: boolean;
  /** The server is unreachable: only installed apps show, and they open offline. */
  offline: boolean;
  platform: AppPlatform;
  refresh: () => Promise<void>;
  /** Install the newest version, or update to it; resolves to success. */
  install: (appId: string) => Promise<boolean>;
  open: (appId: string) => Promise<void>;
  /** Remove the app and its data from this device, for any account. */
  uninstall: (appId: string) => Promise<void>;
  /** Delete the app from the server; an installed copy stays. */
  remove: (appId: string) => Promise<void>;
  /** Small copies of the apps' icons (`file://`) by app id, once they exist. */
  icons: Readonly<Record<string, string>>;
}

/** Run events arrive in bursts; the list refreshes once they settle. */
const EVENT_SETTLE_MS = 600;
/**
 * What a tap on an app does: open it, update and then open it, or install it
 * (installed apps then open from the list).
 */
export async function runPrimaryAction(apps: AppsState, row: AppRow) {
  if (row.state === "installed") await apps.open(row.appId);
  else if (row.state === "update") {
    if (await apps.install(row.appId)) await apps.open(row.appId);
  } else if (row.state === "available") await apps.install(row.appId);
}

const HOST_SDK = sdkMajor(Constants.expoConfig?.sdkVersion);
const PLATFORM: AppPlatform = Platform.OS === "ios" ? "ios" : "android";

/**
 * The route from the app to processes of its workspace, or `null` when the
 * server cannot be reached (installed apps still open offline).
 */
async function appGateway(
  client: AppsClient | null,
  appId: string,
): Promise<AppGatewayLaunch | null> {
  if (!client) return null;
  try {
    const { url, token, domain } = await client.apps.gatewaySession(appId);
    return { url, token, domain };
  } catch {
    return null;
  }
}

/** Apps that are starting; another request for one of them is dropped. */
const opening = new Set<string>();

/**
 * Open the copy of an app installed for `scope`, from the Apps list, a chat
 * or the home screen widget. Resolves to false when this device has no such
 * copy; a copy that fails to start shows an error.
 */
export async function openApp(
  client: AppsClient | null,
  scope: string,
  appId: string,
  installer: AppInstaller = appInstaller(),
): Promise<boolean> {
  // From the registry, not the last render: right after an update the
  // rows still show the previous version, whose files are already gone.
  const copy = (await installer.installed()).find(
    (app) => app.appId === appId && app.scope === scope,
  );
  if (!copy) return false;
  if (opening.has(appId)) return true;
  opening.add(appId);
  try {
    const [request, gateway] = await Promise.all([
      installer.launchRequest(copy),
      appGateway(client, appId),
    ]);
    await openInstalledApp(gateway ? { ...request, gateway } : request);
    // Recently used apps lead the home screen widget.
    void installer.markOpened(appId).catch(() => undefined);
  } catch (cause) {
    showToast({
      title: `Could not open ${copy.name}`,
      message: errorText(cause, "Install it again."),
      tone: "error",
    });
  } finally {
    opening.delete(appId);
  }
  return true;
}

/** Rows and helpers the app actions share. */
interface AppActionContext {
  client: AppsClient | null;
  installer: AppInstaller;
  scope: string;
  latestRows: () => AppRow[];
  reloadInstalled: () => Promise<void>;
}

/** The server's list as the Apps sheet shows it. */
interface AppList {
  published: PublishedApp[];
  /** Fetched once for this account. */
  loaded: boolean;
  loading: boolean;
  error: string | null;
}

const EMPTY_LIST: AppList = {
  published: [],
  loaded: false,
  loading: false,
  error: null,
};

/**
 * The server's app list of one account (`scope`; none while offline), read
 * by React as an external store. Answers to requests made before
 * `invalidate` drop.
 */
class AppListStore {
  private state = EMPTY_LIST;
  private generation = 0;
  private readonly listeners = new Set<() => void>();

  constructor(
    readonly scope: string,
    private readonly server: AppsClient | null,
  ) {}

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  getSnapshot = (): AppList => this.state;

  async refresh(): Promise<void> {
    if (!this.server) return;
    const request = ++this.generation;
    this.set({ loading: true });
    try {
      const apps = await this.server.apps.list();
      if (request !== this.generation) return;
      this.set({ published: apps, loaded: true, error: null });
    } catch (cause) {
      if (request === this.generation)
        this.set({
          error: errorText(cause, "Check your connection and try again."),
        });
    } finally {
      if (request === this.generation) this.set({ loading: false });
    }
  }

  invalidate(): void {
    this.generation += 1;
  }

  /** The app was deleted on the server. */
  drop(appId: string): void {
    this.set({
      published: this.state.published.filter((app) => app.id !== appId),
    });
  }

  private set(change: Partial<AppList>): void {
    this.state = { ...this.state, ...change };
    for (const listener of [...this.listeners]) listener();
  }
}

/** The server's list for the signed-in account; another one starts empty. */
function useServerList(
  server: AppsClient | null,
  scope: string,
  reloadInstalled: () => Promise<void>,
) {
  const store = useMemo(() => new AppListStore(scope, server), [scope, server]);
  const list = useSyncExternalStore(
    store.subscribe,
    store.getSnapshot,
    store.getSnapshot,
  );
  const refresh = useCallback(async () => {
    void reloadInstalled();
    await store.refresh();
  }, [store, reloadInstalled]);
  useEffect(() => {
    void refresh();
    const stop = server ? refreshAfterRuns(server, refresh) : undefined;
    return () => {
      store.invalidate();
      stop?.();
    };
  }, [server, store, refresh]);
  return { ...list, refresh, store };
}

/**
 * Agents publish during runs; a finished run is when a new app appears. Run
 * events arrive in bursts, so the list refreshes once they settle.
 */
function refreshAfterRuns(
  server: AppsClient,
  refresh: () => Promise<void>,
): () => void {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const settle = () => {
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => void refresh(), EVENT_SETTLE_MS);
  };
  const detach = [
    server.realtime.on("harness.session_status", settle),
    server.realtime.onReconnect(settle),
  ];
  return () => {
    if (timer) clearTimeout(timer);
    for (const off of detach) off();
  };
}

/** Small copies of the rows' icons, once they exist. */
function useAppIcons(
  rows: AppRow[],
  server: AppsClient | null,
  installer: AppInstaller,
  iconCache: AppIconCache,
): Record<string, string> {
  const [icons, setIcons] = useState<Record<string, string>>({});
  useEffect(() => {
    let current = true;
    // Icons of apps that are not installed come from the server (online only).
    const fileRequest = server
      ? (appId: string, versionId: string, sha256: string) =>
          server.apps.fileRequest(appId, versionId, sha256)
      : undefined;
    const sources = rows.flatMap((row) => {
      const source = appIconSource(row, installer, fileRequest);
      return source ? [source] : [];
    });
    void iconCache
      .icons(sources)
      .then((next) => {
        if (current)
          setIcons((previous) => (sameIcons(previous, next) ? previous : next));
      })
      .catch(() => undefined);
    return () => {
      current = false;
    };
  }, [rows, server, installer, iconCache]);
  return icons;
}

type Once = <T>(appId: string, idle: T, task: () => Promise<T>) => Promise<T>;

/**
 * Runs one install or open per app at a time; `progress` only shows after
 * the next render, too late for a quick second tap.
 */
function useOnce(): Once {
  const pending = useRef(new Set<string>());
  return useCallback(
    async <T>(appId: string, idle: T, task: () => Promise<T>): Promise<T> => {
      if (pending.current.has(appId)) return idle;
      pending.current.add(appId);
      try {
        return await task();
      } finally {
        pending.current.delete(appId);
      }
    },
    [],
  );
}

/** `record` without `key`. */
function without(
  record: Record<string, number>,
  key: string,
): Record<string, number> {
  return Object.fromEntries(
    Object.entries(record).filter(([name]) => name !== key),
  );
}

/** Installs and updates with their download progress per app. */
function useInstall(context: AppActionContext, once: Once) {
  const { client, installer, scope, latestRows, reloadInstalled } = context;
  const [progress, setProgress] = useState<Record<string, number>>({});
  const install = useCallback(
    (appId: string): Promise<boolean> =>
      once(appId, false, async () => {
        const row = latestRows().find((item) => item.appId === appId);
        const app = row?.published;
        const version = app?.latest_version;
        if (!client || !app || !version) return false;
        const updating = Boolean(row.installed);
        const report = (share: number) => {
          setProgress((current) => ({ ...current, [appId]: share }));
        };
        report(0);
        try {
          const manifest = await client.apps.manifest(
            app.id,
            version.id,
            PLATFORM,
          );
          await installer.install(manifest, {
            scope,
            workspaceId: app.workspace_id,
            fileRequest: (sha256) =>
              client.apps.fileRequest(app.id, version.id, sha256),
            onProgress: ({ done, total }) => {
              report(total ? done / total : 1);
            },
          });
          await reloadInstalled();
          showToast(installedToast(app.name, updating));
          return true;
        } catch (cause) {
          showToast(installFailedToast(app.name, updating, cause));
          return false;
        } finally {
          setProgress((current) => without(current, appId));
        }
      }),
    [client, installer, latestRows, once, reloadInstalled, scope],
  );
  return { install, progress };
}

function installedToast(name: string, updating: boolean): ToastOptions {
  return updating
    ? { title: `${name} updated`, tone: "success" }
    : {
        title: `${name} installed`,
        message: "Open it from Apps.",
        tone: "success",
      };
}

function installFailedToast(
  name: string,
  updating: boolean,
  cause: unknown,
): ToastOptions {
  return {
    title: updating ? `Could not update ${name}` : `Could not install ${name}`,
    message: errorText(cause, "Check the connection and try again."),
    tone: "error",
  };
}

/** Removing from the device and deleting from the server. */
function useRemoval(
  context: AppActionContext,
  list: Pick<AppListStore, "drop">,
) {
  const { client, installer, latestRows, reloadInstalled } = context;
  const nameOf = useCallback(
    (appId: string) =>
      latestRows().find((row) => row.appId === appId)?.name ?? "App",
    [latestRows],
  );
  const uninstall = useCallback(
    async (appId: string) => {
      const name = nameOf(appId);
      try {
        await installer.uninstall(appId);
        await clearAppRuntimeData(appId);
        await reloadInstalled();
        showToast({ title: `${name} removed`, tone: "success" });
      } catch (cause) {
        showToast(failedToast("Could not remove the app", cause));
      }
    },
    [installer, nameOf, reloadInstalled],
  );
  const remove = useCallback(
    async (appId: string) => {
      if (!client) return;
      const name = nameOf(appId);
      try {
        await client.apps.delete(appId);
        list.drop(appId);
        showToast({ title: `${name} deleted`, tone: "success" });
      } catch (cause) {
        showToast(failedToast("Could not delete the app", cause));
      }
    },
    [client, list, nameOf],
  );
  return { uninstall, remove };
}

function failedToast(title: string, cause: unknown): ToastOptions {
  return {
    title,
    message: errorText(cause, "Please try again."),
    tone: "error",
  };
}

/**
 * The apps agents published to the signed-in user, joined with the ones
 * installed on this device, including other accounts' apps, which only open
 * and uninstall. Installed apps open offline; the server list
 * refreshes on demand and whenever a run finishes. While `offline`, the
 * server is not asked and only installed apps show.
 */
export function useApps(
  client: AppsClient | null,
  scope: string,
  installer: AppInstaller = appInstaller(),
  {
    offline = false,
    icons: iconCache = appIconCache(),
  }: {
    offline?: boolean;
    icons?: AppIconCache;
  } = {},
): AppsState {
  const [installed, setInstalled] = useState<InstalledApp[]>([]);
  const server = offline ? null : client;
  const reloadInstalled = useCallback(async () => {
    setInstalled(await installer.installed());
  }, [installer]);
  const list = useServerList(server, scope, reloadInstalled);
  const rows = useMemo(
    () =>
      appRows(list.published, installed, {
        scope,
        platform: PLATFORM,
        hostSdk: HOST_SDK,
      }),
    [list.published, installed, scope],
  );
  const latestRows = useLatest(rows);
  const icons = useAppIcons(rows, server, installer, iconCache);
  const once = useOnce();
  const context = { client, installer, scope, latestRows, reloadInstalled };
  const { install, progress } = useInstall(context, once);
  const { uninstall, remove } = useRemoval(context, list.store);
  const open = useCallback(
    (appId: string): Promise<void> =>
      once(appId, undefined, async () => {
        const row = latestRows().find((item) => item.appId === appId);
        // Another account's app opens without a route: its server is not
        // signed in, so it runs as if offline.
        if (row?.installed && row.otherAccount !== null) {
          await openApp(null, row.installed.scope, appId, installer);
          return;
        }
        // Offline, the app opens at once instead of waiting for a route.
        await openApp(server, scope, appId, installer);
      }),
    [server, installer, latestRows, once, scope],
  );

  return {
    rows,
    loaded: list.loaded,
    loading: list.loading,
    error: list.error,
    progress,
    supported: isAppRuntimeAvailable(),
    offline,
    platform: PLATFORM,
    refresh: list.refresh,
    install,
    open,
    uninstall,
    remove,
    icons,
  };
}

function sameIcons(
  left: Readonly<Record<string, string>>,
  right: Readonly<Record<string, string>>,
): boolean {
  const keys = Object.keys(left);
  return (
    keys.length === Object.keys(right).length &&
    keys.every((key) => left[key] === right[key])
  );
}
