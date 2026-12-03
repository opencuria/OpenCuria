/** Find or start the installed app a window query names, and wait for its window. */

import { setTimeout as sleep } from "node:timers/promises";
import type { Native, Write } from "./protocol.js";
import { appsOf } from "./replies.js";
import { describe } from "./tree.js";
import {
  single,
  windowLine,
  windowMatches,
  type AppInfo,
  type WindowInfo,
  type WindowQuery,
} from "./windowMatching.js";

const LAUNCH_TIMEOUT_MS = 20000;
/** After this long without a window of the app's name, take any one new window. */
const NAMELESS_WINDOW_AFTER_MS = 1500;

/** Driver access the launcher works with. */
export interface Desktop {
  native: Native;
  write: Write;
  windows: () => Promise<WindowInfo[]>;
}

/** One lookup of an installed app for a query that found no open window. */
interface Launch {
  app: AppInfo;
  query: WindowQuery;
  /** The app name the query gives, lower case. */
  name: string;
  /** Every window open before the launch. */
  before: readonly WindowInfo[];
}

/**
 * The app name a query gives when launching could produce the window it
 * means: a title names one existing window, so it cannot.
 */
export function launchableName(query: WindowQuery): string | undefined {
  if (typeof query === "string") return query.toLowerCase();
  if (query instanceof RegExp) return undefined;
  const plainApp =
    query.title === undefined && query.windowId === undefined
      ? query.app
      : undefined;
  return typeof plainApp === "string" ? plainApp.toLowerCase() : undefined;
}

function installedMatches(apps: readonly AppInfo[], name: string): AppInfo[] {
  const candidates = apps.filter(
    (app) =>
      app.displayName.toLowerCase() === name ||
      app.id.toLowerCase().replace(/\.desktop$/, "") === name,
  );
  return candidates.length
    ? candidates
    : apps.filter((app) => app.displayName.toLowerCase().includes(name));
}

/** An installed app's own open windows (their class can differ from its name). */
function runningWindow(
  app: AppInfo,
  all: readonly WindowInfo[],
): WindowInfo | undefined {
  const running = (app.windows ?? []).filter((window) =>
    all.some((open) => open.id === window.id),
  );
  if (running.length > 1) {
    throw new Error(
      `Several windows of ${app.displayName} are open; pass { windowId } or a title:\n${running.slice(0, 12).map(windowLine).join("\n")}`,
    );
  }
  const [own] = running;
  return own && all.find((open) => open.id === own.id);
}

/**
 * The window of the installed app the query names: one already open, else
 * the app is started. Undefined when no installed app matches.
 */
export async function installedAppWindow(
  desktop: Desktop,
  query: WindowQuery,
  name: string,
  all: readonly WindowInfo[],
): Promise<WindowInfo | undefined> {
  const loose = installedMatches(appsOf(await desktop.native("apps")), name);
  const [app] = loose;
  if (loose.length === 1 && app) {
    const open = runningWindow(app, all);
    if (open) return open;
    return await launchAndWait(desktop, { app, query, name, before: all });
  }
  if (loose.length > 1 && !all.some((window) => windowMatches(window, query))) {
    throw new Error(
      `Several installed apps match ${describe(query)}; pass the exact name:\n${loose
        .slice(0, 10)
        .map((candidate) => `${candidate.displayName} (${candidate.id})`)
        .join("\n")}`,
    );
  }
  return undefined;
}

/**
 * An app that waits for an answer (crash recovery, a modal question) refuses
 * to start again: hand the agent that dialog instead.
 */
async function waitingDialog(
  desktop: Desktop,
  app: AppInfo,
): Promise<WindowInfo | undefined> {
  const words = app.displayName
    .toLowerCase()
    .split(/\W+/)
    .filter((word) => word.length >= 4);
  const open = await desktop.windows();
  const related = (window: WindowInfo) =>
    words.some((word) =>
      `${window.title ?? ""} ${window.app}`.toLowerCase().includes(word),
    );
  const classes = new Set(open.filter(related).map((window) => window.app));
  const dialog = single(
    open.filter(
      (window) =>
        (window.window_type === "dialog" || window.modal) &&
        (related(window) || classes.has(window.app)),
    ),
  );
  if (!dialog) return undefined;
  desktop.write(
    `[${app.displayName} is waiting for a dialog; bound to it: ${windowLine(dialog)}. Answer it, then call getApp again for the main window.]`,
    "cua.state",
  );
  return dialog;
}

async function launchAndWait(
  desktop: Desktop,
  launch: Launch,
): Promise<WindowInfo> {
  try {
    await desktop.native("launch_app", { app: launch.app.id });
  } catch (error) {
    const dialog = await waitingDialog(desktop, launch.app);
    if (dialog) return dialog;
    throw error;
  }
  const window =
    (await newWindow(desktop, launch)) ??
    (await waitingDialog(desktop, launch.app));
  if (window) return window;
  throw new Error(
    `Launched ${launch.app.displayName}, but no window appeared within 20 s.`,
  );
}

/**
 * The new window that belongs to the launched app. Launchers (exo-open,
 * flatpak, scripts) start programs whose windows carry another name: take the
 * one new window then.
 */
function launchedWindow(
  launch: Launch,
  current: readonly WindowInfo[],
  nameless: boolean,
): WindowInfo | undefined {
  const before = new Set(launch.before.map((window) => window.id));
  const fresh = current.filter(
    (window) =>
      !before.has(window.id) &&
      ["normal", "dialog"].includes(window.window_type ?? "normal"),
  );
  const own = fresh.filter(
    (window) =>
      windowMatches(window, launch.query) ||
      window.app.toLowerCase().includes(launch.name) ||
      launch.name.includes(window.app.toLowerCase()),
  );
  return single(own) ?? (nameless ? single(fresh) : undefined);
}

/**
 * Wait for the launched app's window. Apps with a start or splash window
 * replace it right away: only a window that is still there a moment later is
 * the app's window.
 */
async function newWindow(
  desktop: Desktop,
  launch: Launch,
): Promise<WindowInfo | undefined> {
  const deadline = Date.now() + LAUNCH_TIMEOUT_MS;
  let candidate: WindowInfo | undefined;
  while (Date.now() < deadline) {
    await sleep(250);
    const nameless =
      Date.now() > deadline - LAUNCH_TIMEOUT_MS + NAMELESS_WINDOW_AFTER_MS;
    const next = launchedWindow(launch, await desktop.windows(), nameless);
    if (next && candidate?.id === next.id) {
      announceDialog(desktop, launch.app, next);
      return next;
    }
    candidate = next;
    if (next) await sleep(600);
  }
  return undefined;
}

/**
 * A question the app asks first (settings apps' main windows are dialogs
 * too, but belong to no other window).
 */
function announceDialog(
  desktop: Desktop,
  app: AppInfo,
  window: WindowInfo,
): void {
  if (window.modal || (window.window_type === "dialog" && window.transient_for))
    desktop.write(
      `[${app.displayName} opened with a dialog; bound to it: ${windowLine(window)}. Answer it, then call getApp again for the main window.]`,
      "cua.state",
    );
}
