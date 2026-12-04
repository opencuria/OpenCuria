/** Desktop windows and installed apps: their shapes, query matching and lines. */

import { textMatches, type TextPattern } from "./tree.js";

export interface WindowInfo {
  id: number;
  app: string;
  title?: string;
  focused?: boolean;
  modal?: boolean;
  window_type?: string;
  transient_for?: number;
}
interface WindowQueryObject {
  windowId?: number;
  app?: TextPattern;
  title?: TextPattern;
  type?: string;
  modal?: boolean;
}
export type WindowQuery = string | RegExp | WindowQueryObject;
export interface AppInfo {
  id: string;
  displayName: string;
  windows?: WindowInfo[];
}

const POPUP_WINDOWS = new Set([
  "menu",
  "popup_menu",
  "dropdown_menu",
  "combo",
  "tooltip",
  "notification",
  "dnd",
]);

/**
 * The `windowId` a getApp target names, or undefined when the target is a
 * query: any object but a RegExp that has the key names a window.
 */
export function windowIdOf(target: unknown): { windowId: unknown } | undefined {
  return typeof target === "object" &&
    target !== null &&
    !(target instanceof RegExp) &&
    "windowId" in target
    ? { windowId: target.windowId }
    : undefined;
}

function unsetOrEqual<T>(wanted: T | undefined, actual: T): boolean {
  return wanted === undefined || wanted === actual;
}

export function windowMatches(window: WindowInfo, query: WindowQuery): boolean {
  if (typeof query === "string" || query instanceof RegExp) {
    return textMatches(query, `${window.app}\n${window.title ?? ""}`);
  }
  return (
    unsetOrEqual(query.windowId, window.id) &&
    textMatches(query.app, window.app) &&
    textMatches(query.title, window.title ?? "") &&
    unsetOrEqual(query.type, window.window_type) &&
    unsetOrEqual(query.modal, !!window.modal)
  );
}

/**
 * The windows a query means. An open menu or popover is a window of the app
 * too, but not the one meant.
 */
export function matchingWindows(
  all: readonly WindowInfo[],
  query: WindowQuery,
): WindowInfo[] {
  const matching = all.filter((window) => windowMatches(window, query));
  if (matching.length <= 1) return matching;
  const main = matching.filter(
    (window) => !POPUP_WINDOWS.has(window.window_type ?? "normal"),
  );
  return main.length ? main : matching;
}

/** The only window, or the only focused one among several. */
export function single(list: readonly WindowInfo[]): WindowInfo | undefined {
  if (list.length === 1) return list[0];
  const focused = list.filter((window) => window.focused);
  return focused.length === 1 ? focused[0] : undefined;
}

export function windowLine(window: WindowInfo): string {
  const states = [
    window.window_type && window.window_type !== "normal"
      ? window.window_type
      : "",
    window.modal ? "modal" : "",
    window.focused ? "focused" : "",
  ].filter(Boolean);
  const title = window.title ? ` “${window.title}”` : "";
  const shown = states.length ? ` (${states.join(", ")})` : "";
  return `${String(window.id)} ${window.app}${title}${shown}`;
}

export function appLine(app: AppInfo): string {
  const open = app.windows?.length
    ? ` — open: ${app.windows.map((window) => window.id).join(", ")}`
    : "";
  return `${app.displayName} (${app.id.replace(/\.desktop$/, "")})${open}`;
}
