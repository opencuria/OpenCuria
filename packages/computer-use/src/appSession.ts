/** One bound window: element lookup, observation and driver calls for an app handle. */

import { setTimeout as sleep } from "node:timers/promises";
import type { Native, NativeArgs, NativeReply, Write } from "./protocol.js";
import { screenshotOf, treeOf, type Rect, type Screenshot } from "./replies.js";
import {
  describe,
  element,
  exact,
  isQuery,
  isVec2,
  nodeMatches,
  queryObject,
  suits,
  type ElementInfo,
  type Node,
  type ObservationOptions,
  type Purpose,
  type Query,
  type Target,
  type Tree,
  type Vec2,
} from "./tree.js";
import { baseline, diff, limit, render, type Baseline } from "./treeText.js";
import { windowLine, type WindowInfo } from "./windowMatching.js";
import type { ResolveWindow } from "./windows.js";

/** Native I/O and window lookup that an app handle works with. */
export interface AppContext {
  native: Native;
  write: Write;
  emitImage: (value: Uint8Array) => Promise<void>;
  resolveWindow: ResolveWindow;
}

export interface ScreenshotOptions {
  emit?: boolean | undefined;
  maxDimension?: number | undefined;
  region?: Target | Rect | undefined;
}

/** Where an action goes: an element of the tree or window coordinates. */
export type Located = { elementId: number } | { coordinates: Vec2 };

interface WaitOptions {
  timeout: number;
  gone: boolean;
  emit: boolean;
}

const REPLACED_WINDOW =
  /Bind this window again|window (?:is not visible|was closed|closed during)/i;
const STALE_ELEMENT = /no longer exists|was replaced|unknown for this window/;

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : "";
}

export function nodeLine(node: Node): string {
  return `${String(node.id)} ${node.line}`;
}

/** Poll cheaply, but re-read everything about once a second: some toolkits miss change events. */
function poller(): () => boolean {
  let lastFresh = Date.now();
  return () => {
    if (Date.now() - lastFresh < 1000) return false;
    lastFresh = Date.now();
    return true;
  };
}

/**
 * Narrow several matches to the one an action means. Labels often repeat a
 * control's name; actions mean the control. Some toolkits mirror a widget as
 * an empty shell (LibreOffice's second menu bar); the one with content is the
 * operable one.
 */
function narrow(
  tree: Tree,
  matches: Node[],
  query: Query,
  purpose: Purpose,
): Node {
  const parents = new Set(tree.nodes.map((node) => node.parent));
  let narrowed = matches;
  for (const prefer of [
    (node: Node) => suits(node, purpose),
    // An open menu's item rather than its twin in a closed menu.
    (node: Node) => !node.folded,
    (node: Node) => !!node.popup,
    (node: Node) => exact(node, query),
    (node: Node) => parents.has(node.id),
  ]) {
    const kept = narrowed.filter(prefer);
    if (kept.length) narrowed = kept;
    const [only] = narrowed;
    if (narrowed.length === 1 && only) return only;
  }
  throw new Error(
    `${String(matches.length)} elements match ${describe(query)}; add role/name/states, or index (0-based):\n${matches
      .slice(0, 8)
      .map(nodeLine)
      .join("\n")}`,
  );
}

/** The match a query picks, undefined while none does yet. */
function choose(
  tree: Tree,
  matches: Node[],
  query: Query,
  purpose: Purpose,
): Node | undefined {
  const index = queryObject(query)?.index;
  if (index !== undefined) return matches[index];
  if (matches.length <= 1) return matches[0];
  return narrow(tree, matches, query, purpose);
}

function screenshotNote(shot: Screenshot): string {
  const region = shot.region
    ? ` of window region ${shot.region.join(",")}`
    : "";
  const scale = shot.scale !== 1 ? `, scale ${String(shot.scale)}` : "";
  return `[Screenshot ${String(shot.width)}×${String(shot.height)}${region}${scale}. Coordinates read from this image work directly with click/scroll/drag.]`;
}

export class AppSession {
  /** Called after a replaced window was bound again. */
  onRebound: (window: WindowInfo) => void = () => undefined;
  private readonly baselines = new Map<string, Baseline>();
  /** An app bound by name (not by window ID) follows a replaced window. */
  private readonly byQuery: boolean;

  private constructor(
    private readonly context: AppContext,
    private readonly target: unknown,
    public window: WindowInfo,
    private binding: NativeReply,
  ) {
    this.byQuery = !(
      typeof target === "object" &&
      target !== null &&
      !(target instanceof RegExp) &&
      "windowId" in target
    );
  }

  /** Bind the window that `target` names. */
  static async bind(context: AppContext, target: unknown): Promise<AppSession> {
    const window = await context.resolveWindow(target);
    const binding = await context.native("bind", { windowId: window.id });
    return new AppSession(context, target, window, binding);
  }

  base(): { windowId: number; identity: unknown } {
    return { windowId: this.window.id, identity: this.binding["identity"] };
  }

  /** Report an observation on the agent's state channel. */
  write(text: string): void {
    this.context.write(text, "cua.state");
  }

  /**
   * Apps replace windows (start screens, first-run pages, restarts): an app
   * bound by name follows when exactly one window matches again.
   */
  async call(op: string, args: NativeArgs = {}): Promise<NativeReply> {
    try {
      return await this.context.native(op, args);
    } catch (error) {
      if (!this.byQuery || !REPLACED_WINDOW.test(messageOf(error))) throw error;
      await this.rebind(error);
      return await this.context.native(op, { ...args, ...this.base() });
    }
  }

  private async rebind(error: unknown): Promise<void> {
    const next = (await this.replacement()) ?? (await this.relaunched(error));
    this.window = next;
    this.binding = await this.context.native("bind", { windowId: next.id });
    this.baselines.clear();
    this.onRebound(next);
    this.write(`[The window was replaced; now bound to ${windowLine(next)}]`);
  }

  /** The app may still be closing or opening its replacement: wait for one matching window. */
  private async replacement(): Promise<WindowInfo | undefined> {
    const deadline = Date.now() + 8000;
    while (Date.now() < deadline) {
      try {
        return await this.context.resolveWindow(this.target, 0, false);
      } catch (lookup) {
        if (messageOf(lookup).includes("Several windows")) throw lookup;
        await sleep(300);
      }
    }
    return undefined;
  }

  /** Start the app again when no replacement appeared; else the call's own error stands. */
  private async relaunched(error: unknown): Promise<WindowInfo> {
    try {
      return await this.context.resolveWindow(this.target, 0, true);
    } catch {
      throw error;
    }
  }

  async readTree(options: ObservationOptions = {}): Promise<Tree> {
    const root =
      options.root === undefined
        ? undefined
        : await this.elementId(options.root);
    return treeOf(
      await this.call("state", {
        ...this.base(),
        text: true,
        root,
        maxNodes: options.maxNodes,
        fresh: options.disableDiffing ? true : undefined,
      }),
    );
  }

  async candidates(
    query: Query,
    fresh = false,
  ): Promise<{ tree: Tree; matches: Node[] }> {
    const tree = await this.readTree({
      root: queryObject(query)?.within,
      disableDiffing: fresh,
    });
    return {
      tree,
      matches: tree.nodes.filter((node) => nodeMatches(node, query)),
    };
  }

  private async pick(
    query: Query,
    timeoutMs = 5000,
    purpose: Purpose = "any",
  ): Promise<Node> {
    const deadline = Date.now() + timeoutMs;
    const fresh = poller();
    for (let first = true; ; first = false) {
      const { tree, matches } = await this.candidates(query, !first && fresh());
      const chosen = choose(tree, matches, query, purpose);
      if (chosen) return chosen;
      if (Date.now() >= deadline) {
        throw new Error(
          `No element matches ${describe(query)} after ${String(timeoutMs)} ms${tree.truncated ? " (the tree was partial; pass within/root)" : ""}. Use app.find() to inspect candidates.`,
        );
      }
      await sleep(200);
    }
  }

  async elementId(
    target: Target,
    timeoutMs?: number,
    purpose: Purpose = "any",
  ): Promise<number> {
    if (typeof target === "number") {
      if (!Number.isSafeInteger(target))
        throw new Error(
          "Element IDs are integers from the accessibility state.",
        );
      return target;
    }
    if (isVec2(target))
      throw new Error(
        "This method needs an element (ID or query), not coordinates.",
      );
    if (!isQuery(target))
      throw new Error(
        'Pass an element ID, a query such as { role: "button", name: "Save" }, or [x, y].',
      );
    return (await this.pick(target, timeoutMs, purpose)).id;
  }

  async locate(
    target: Target,
    timeoutMs?: number,
    purpose: Purpose = "act",
  ): Promise<Located> {
    if (isVec2(target)) return { coordinates: target };
    return { elementId: await this.elementId(target, timeoutMs, purpose) };
  }

  /** Run an action on a target; a stale query target is resolved again once. */
  async act<T>(
    target: Target,
    timeoutMs: number | undefined,
    run: (located: Located) => Promise<T>,
    purpose: Purpose = "act",
  ): Promise<T> {
    const located = await this.locate(target, timeoutMs, purpose);
    try {
      return await run(located);
    } catch (error) {
      if (isQuery(target) && STALE_ELEMENT.test(messageOf(error))) {
        return await run(await this.locate(target, timeoutMs, purpose));
      }
      throw error;
    }
  }

  /** Report a tree, as changes since the last report under the same key when shorter. */
  emitState(key: string, tree: Tree, options: ObservationOptions): string {
    const full = render(tree);
    if (options.emit === false) return full;
    const previous = this.baselines.get(key);
    let shown = full;
    if (previous && !options.disableDiffing) {
      const changes = diff(previous, tree);
      if (changes.length < full.length * 0.7) shown = changes;
    }
    this.write(limit(shown));
    this.baselines.set(key, baseline(tree));
    return full;
  }

  async waitFor(
    query: Query,
    wait: WaitOptions,
  ): Promise<ElementInfo | undefined> {
    const deadline = Date.now() + wait.timeout;
    const fresh = poller();
    for (let first = true; ; first = false) {
      const { matches } = await this.candidates(query, !first && fresh());
      const [match] = matches;
      if (match !== undefined && !wait.gone) {
        if (wait.emit) this.write(matches.slice(0, 5).map(nodeLine).join("\n"));
        return element(match);
      }
      if (match === undefined && wait.gone) {
        if (wait.emit) this.write(`Gone: ${describe(query)}`);
        return undefined;
      }
      if (Date.now() >= deadline) throw waitTimeout(query, wait, match);
      await sleep(250);
    }
  }

  private async region(
    region: Target | Rect | undefined,
  ): Promise<Rect | number | undefined> {
    if (region === undefined) return undefined;
    if (Array.isArray(region) && region.length === 4) return region;
    return await this.elementId(region);
  }

  private async capture(
    options: ScreenshotOptions,
    text: boolean,
    observation: ObservationOptions,
  ): Promise<{ reply: NativeReply; shot: Screenshot; bytes: Buffer }> {
    const region = await this.region(options.region);
    const root =
      observation.root === undefined
        ? undefined
        : await this.elementId(observation.root);
    const reply = await this.call("state", {
      ...this.base(),
      image: true,
      text,
      region,
      root,
      maxDimension: options.maxDimension,
      maxNodes: observation.maxNodes,
    });
    const shot = screenshotOf(reply);
    return { reply, shot, bytes: Buffer.from(shot.image, "base64") };
  }

  private async show(shot: Screenshot, bytes: Buffer): Promise<void> {
    await this.context.emitImage(bytes);
    if (shot.region || shot.scale !== 1) this.write(screenshotNote(shot));
  }

  async screenshot(options: ScreenshotOptions): Promise<Buffer> {
    const { shot, bytes } = await this.capture(options, false, {});
    if (options.emit !== false) await this.show(shot, bytes);
    return bytes;
  }

  async stateAndScreenshot(
    options: ScreenshotOptions & ObservationOptions,
  ): Promise<{ state: string; screenshot: Buffer }> {
    const { reply, shot, bytes } = await this.capture(options, true, options);
    const state = this.emitState(
      describe(options.root ?? null),
      treeOf(reply),
      options,
    );
    if (options.emit !== false) await this.show(shot, bytes);
    return { state, screenshot: bytes };
  }
}

function waitTimeout(
  query: Query,
  wait: WaitOptions,
  match: Node | undefined,
): Error {
  const timeout = String(wait.timeout);
  return new Error(
    wait.gone && match
      ? `waitFor timed out after ${timeout} ms: ${describe(query)} is still present (${nodeLine(match)})`
      : `waitFor timed out after ${timeout} ms: nothing matches ${describe(query)}. Use app.find() to inspect candidates.`,
  );
}
