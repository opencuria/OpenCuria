/** Window inventory and lookup by query, launching an installed app when no window matches. */

import { setTimeout as sleep } from "node:timers/promises";
import { installedAppWindow, launchableName, type Desktop } from "./launch.js";
import { isRecord, type Native, type Write } from "./protocol.js";
import { windowsOf } from "./replies.js";
import { describe } from "./tree.js";
import {
  matchingWindows,
  windowLine,
  type WindowInfo,
  type WindowQuery,
} from "./windowMatching.js";

/** Finds the window a getApp target names; see {@link createWindows}. */
export type ResolveWindow = (
  target: unknown,
  timeoutMs?: number,
  launch?: boolean,
) => Promise<WindowInfo>;

function isWindowQuery(target: unknown): target is WindowQuery {
  return (
    typeof target === "string" ||
    target instanceof RegExp ||
    (typeof target === "object" && target !== null)
  );
}

/** The `windowId` a target names, or undefined when it is a query. */
function windowIdOf(target: unknown): { windowId: unknown } | undefined {
  return isRecord(target) && "windowId" in target
    ? { windowId: target["windowId"] }
    : undefined;
}

export function createWindows(
  native: Native,
  write: Write,
): { windows: () => Promise<WindowInfo[]>; resolveWindow: ResolveWindow } {
  async function windows(): Promise<WindowInfo[]> {
    return windowsOf(await native("windows"));
  }
  const desktop: Desktop = { native, write, windows };

  async function windowById(id: unknown): Promise<WindowInfo> {
    if (typeof id !== "number" || !Number.isSafeInteger(id) || id <= 0)
      throw new Error(
        "getApp requires { windowId } from listWindows(), an app name, or { app, title }.",
      );
    const found = (await windows()).find((window) => window.id === id);
    if (!found) throw new Error(`Window ${String(id)} is unavailable.`);
    return found;
  }

  /** One open window the query means; several are an error the agent must resolve. */
  function onlyMatch(
    all: readonly WindowInfo[],
    query: WindowQuery,
  ): WindowInfo | undefined {
    const matching = matchingWindows(all, query);
    if (matching.length > 1) {
      throw new Error(
        `Several windows match ${describe(query)}; pass { windowId } or a title:\n${matching.slice(0, 12).map(windowLine).join("\n")}`,
      );
    }
    return matching[0];
  }

  async function resolveQuery(
    query: WindowQuery,
    timeoutMs: number,
    launch: boolean,
  ): Promise<WindowInfo> {
    const deadline = Date.now() + timeoutMs;
    const name = launch ? launchableName(query) : undefined;
    for (;;) {
      const all = await windows();
      const found =
        onlyMatch(all, query) ??
        (name === undefined
          ? undefined
          : await installedAppWindow(desktop, query, name, all));
      if (found) return found;
      if (Date.now() >= deadline) {
        throw new Error(
          `No open window matches ${describe(query)}. Open windows:\n${all.slice(0, 20).map(windowLine).join("\n") || "(none)"}`,
        );
      }
      await sleep(200);
    }
  }

  async function resolveWindow(
    target: unknown,
    timeoutMs = 0,
    launch = true,
  ): Promise<WindowInfo> {
    const byId = windowIdOf(target);
    if (byId) return await windowById(byId.windowId);
    if (!isWindowQuery(target))
      throw new Error(
        "getApp requires an app name, a RegExp, { windowId }, or { app, title }.",
      );
    return await resolveQuery(target, timeoutMs, launch);
  }

  return { windows, resolveWindow };
}
