import { setTimeout as sleep } from 'node:timers/promises';
import type { Native, NativeReply, Write } from './protocol.js';
import {
  baseline, describe, diff, element, exact, isQuery, isVec2, limit, nodeMatches, render, suits,
  type Baseline, type Node, type ObservationOptions, type Purpose, type Query, type Target, type Tree, type Vec2,
} from './tree.js';
import { windowLine, type WindowInfo } from './windows.js';

type ScreenshotOptions = { emit?: boolean; maxDimension?: number; region?: Target | [number, number, number, number] };

/** Native I/O and window lookup that an app handle works with. */
export type AppContext = {
  native: Native;
  write: Write;
  emitImage: (value: Uint8Array) => Promise<void>;
  resolveWindow: (target: unknown, timeoutMs?: number, launch?: boolean) => Promise<WindowInfo>;
};

/** Bind the window that `target` names and return its agent-facing app handle. */
export async function bindApp({ native, write, emitImage, resolveWindow }: AppContext, target: unknown, options: { emit?: boolean } = {}) {
  let window = await resolveWindow(target);
  let binding = await native('bind', { windowId: window.id });
  const base = () => ({ windowId: window.id, identity: binding.identity });
  const baselines = new Map<string, Baseline>();
  const byQuery = !(target && typeof target === 'object' && !(target instanceof RegExp) && 'windowId' in target);
  /** Apps replace windows (start screens, first-run pages, restarts): an
   * app bound by name follows when exactly one window matches again. */
  async function call(op: string, args: Record<string, unknown> = {}): Promise<NativeReply> {
    try {
      return await native(op, args);
    } catch (error) {
      if (!byQuery || !/Bind this window again|window (?:is not visible|was closed|closed during)/i.test(String((error as Error).message))) throw error;
      // The app may still be closing or opening its replacement: wait for
      // one matching window, then start the app again if none appears.
      let next: WindowInfo | undefined;
      const deadline = Date.now() + 8000;
      while (!next && Date.now() < deadline) {
        try { next = await resolveWindow(target, 0, false); } catch (lookup) {
          if (/Several windows/.test(String((lookup as Error).message))) throw lookup;
          await sleep(300);
        }
      }
      if (!next) {
        try { next = await resolveWindow(target, 0, true); } catch { throw error; }
      }
      window = next;
      binding = await native('bind', { windowId: window.id });
      baselines.clear();
      app.windowId = window.id;
      app.window = window;
      write(`[The window was replaced; now bound to ${windowLine(window)}]`, 'cua.state');
      return await native(op, { ...args, ...base() });
    }
  }

  async function readTree(options: { root?: Target; maxNodes?: number; disableDiffing?: boolean } = {}): Promise<Tree> {
    const root = options.root === undefined ? undefined : await elementId(options.root);
    return await call('state', { ...base(), text: true, root, maxNodes: options.maxNodes, fresh: options.disableDiffing || undefined }) as Tree;
  }

  async function candidates(query: Query, fresh = false): Promise<{ tree: Tree; matches: Node[] }> {
    const within = typeof query === 'object' && !(query instanceof RegExp) ? query.within : undefined;
    const tree = await readTree({ root: within, disableDiffing: fresh });
    return { tree, matches: tree.nodes.filter((node) => nodeMatches(node, query)) };
  }

  /** Poll cheaply, but re-read everything about once a second: some toolkits miss change events. */
  function poller() {
    let lastFresh = Date.now();
    return () => {
      if (Date.now() - lastFresh < 1000) return false;
      lastFresh = Date.now();
      return true;
    };
  }

  async function pick(query: Query, timeoutMs = 5000, purpose: Purpose = 'any'): Promise<Node> {
    const deadline = Date.now() + timeoutMs;
    const fresh = poller();
    let first = true;
    while (true) {
      const { tree, matches } = await candidates(query, !first && fresh());
      first = false;
      const index = typeof query === 'object' && !(query instanceof RegExp) ? query.index : undefined;
      if (index !== undefined) {
        if (matches[index]) return matches[index];
      } else if (matches.length === 1) {
        return matches[0];
      } else if (matches.length > 1) {
        // Labels often repeat a control's name; actions mean the control.
        // Some toolkits mirror a widget as an empty shell (LibreOffice's second
        // menu bar); the one with content is the operable one.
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
          if (narrowed.length === 1) return narrowed[0];
        }
        throw new Error(`${matches.length} elements match ${describe(query)}; add role/name/states, or index (0-based):\n${matches.slice(0, 8).map((node) => `${node.id} ${node.line}`).join('\n')}`);
      }
      if (Date.now() >= deadline) {
        throw new Error(`No element matches ${describe(query)} after ${timeoutMs} ms${tree.truncated ? ' (the tree was partial; pass within/root)' : ''}. Use app.find() to inspect candidates.`);
      }
      await sleep(200);
    }
  }

  async function elementId(target: Target, timeoutMs?: number, purpose: Purpose = 'any'): Promise<number> {
    if (typeof target === 'number') {
      if (!Number.isSafeInteger(target)) throw new Error('Element IDs are integers from the accessibility state.');
      return target;
    }
    if (isVec2(target)) throw new Error('This method needs an element (ID or query), not coordinates.');
    if (!isQuery(target)) throw new Error('Pass an element ID, a query such as { role: "button", name: "Save" }, or [x, y].');
    return (await pick(target, timeoutMs, purpose)).id;
  }

  async function locate(target: Target, timeoutMs?: number, purpose: Purpose = 'act'): Promise<{ elementId: number } | { coordinates: Vec2 }> {
    if (isVec2(target)) return { coordinates: target };
    return { elementId: await elementId(target, timeoutMs, purpose) };
  }

  async function act<T>(target: Target, timeoutMs: number | undefined, run: (located: { elementId: number } | { coordinates: Vec2 }) => Promise<T>, purpose: Purpose = 'act'): Promise<T> {
    const located = await locate(target, timeoutMs, purpose);
    try {
      return await run(located);
    } catch (error) {
      if (isQuery(target) && /no longer exists|was replaced|unknown for this window/.test(String((error as Error).message))) {
        return await run(await locate(target, timeoutMs, purpose));
      }
      throw error;
    }
  }

  function emitState(key: string, tree: Tree, options: ObservationOptions) {
    const full = render(tree);
    if (options.emit === false) return full;
    const previous = baselines.get(key);
    let shown = full;
    if (previous && !options.disableDiffing) {
      const changes = diff(previous, tree);
      if (changes.length < full.length * 0.7) shown = changes;
    }
    write(limit(shown), 'cua.state');
    baselines.set(key, baseline(tree));
    return full;
  }

  async function screenshot(options: ScreenshotOptions, text: boolean, observation: ObservationOptions = {}) {
    let region: unknown = options.region;
    if (region !== undefined && !(Array.isArray(region) && region.length === 4)) region = await elementId(region as Target);
    const root = observation.root === undefined ? undefined : await elementId(observation.root);
    const result = await call('state', { ...base(), image: true, text, region, root, maxDimension: options.maxDimension, maxNodes: observation.maxNodes });
    const bytes = Buffer.from(result.image, 'base64');
    let state: string | undefined;
    if (text) state = emitState(describe(observation.root ?? null), result as Tree, { ...observation, emit: options.emit });
    if (options.emit !== false) {
      await emitImage(bytes);
      if (result.region || result.scale !== 1) {
        write(`[Screenshot ${result.width}×${result.height}${result.region ? ` of window region ${result.region.join(',')}` : ''}${result.scale !== 1 ? `, scale ${result.scale}` : ''}. Coordinates read from this image work directly with click/scroll/drag.]`, 'cua.state');
      }
    }
    return { state, screenshot: bytes };
  }

  const app = {
    windowId: window.id,
    window,
    getAXState: async (options: ObservationOptions = {}) => emitState(describe(options.root ?? null), await readTree(options), options),
    getScreenshot: async (options: ScreenshotOptions = {}) => (await screenshot(options, false)).screenshot,
    getAXStateAndScreenshot: async (options: ScreenshotOptions & ObservationOptions = {}) => {
      const result = await screenshot(options, true, options);
      return { state: result.state as string, screenshot: result.screenshot };
    },
    find: async (query: Query, options: { emit?: boolean; limit?: number } = {}) => {
      if (!isQuery(query)) throw new Error('find expects a string, RegExp or { role, name, text, value, states, within }.');
      const { tree, matches } = await candidates(query);
      if (options.emit !== false) {
        const shown = Math.max(1, options.limit ?? 30);
        write(`${matches.length
          ? [...matches.slice(0, shown).map((node) => `${node.id} ${node.line}`), ...(matches.length > shown ? [`… ${matches.length - shown} more (pass { limit } or a narrower query)`] : [])].join('\n')
          : `No element matches ${describe(query)}${tree.truncated ? ' (the tree was partial)' : ''}`}`, 'cua.state');
      }
      return matches.map(element);
    },
    waitFor: async (query: Query, options: { timeoutMs?: number; gone?: boolean; emit?: boolean } = {}) => {
      if (!isQuery(query)) throw new Error('waitFor expects a string, RegExp or { role, name, text, value, states, within }.');
      const timeout = options.timeoutMs ?? 10000;
      if (!Number.isFinite(timeout) || timeout < 0) throw new Error('timeoutMs must be a non-negative number.');
      const deadline = Date.now() + timeout;
      const fresh = poller();
      let first = true;
      while (true) {
        const { matches } = await candidates(query, !first && fresh());
        first = false;
        if (!options.gone && matches.length) {
          if (options.emit !== false) write(`${matches.slice(0, 5).map((node) => `${node.id} ${node.line}`).join('\n')}`, 'cua.state');
          return element(matches[0]);
        }
        if (options.gone && !matches.length) {
          if (options.emit !== false) write(`Gone: ${describe(query)}`, 'cua.state');
          return undefined;
        }
        if (Date.now() >= deadline) {
          throw new Error(options.gone
            ? `waitFor timed out after ${timeout} ms: ${describe(query)} is still present (${matches[0].id} ${matches[0].line})`
            : `waitFor timed out after ${timeout} ms: nothing matches ${describe(query)}. Use app.find() to inspect candidates.`);
        }
        await sleep(250);
      }
    },
    click: async (target: Target, options: { mouseButton?: string; clickCount?: number; durationMs?: number; key?: string; timeoutMs?: number } = {}) => {
      const { timeoutMs, ...click } = options;
      if (click.durationMs !== undefined && (!Number.isSafeInteger(click.durationMs) || click.durationMs < 0)) throw new Error('durationMs must be a non-negative safe integer.');
      await act(target, timeoutMs, (located) => call('click', { ...base(), ...located, ...click }));
    },
    hover: async (target: Target, options: { timeoutMs?: number } = {}) => {
      await act(target, options.timeoutMs, (located) => call('hover', { ...base(), ...located }));
    },
    focus: async (target: Target, options: { timeoutMs?: number } = {}) => {
      await act(target, options.timeoutMs, async (located) => {
        if ('coordinates' in located) await call('click', { ...base(), ...located });
        else await call('focus', { ...base(), ...located });
      });
    },
    drag: async (from: Target, to: Target, options: { timeoutMs?: number } = {}) => {
      const start = await locate(from, options.timeoutMs);
      const end = await locate(to, options.timeoutMs);
      await call('drag', {
        ...base(),
        ...('coordinates' in start ? { from: start.coordinates } : { fromElementId: start.elementId }),
        ...('coordinates' in end ? { to: end.coordinates } : { toElementId: end.elementId }),
      });
    },
    scroll: async (target: Target, direction: string, distance?: number | { pixels: number }) => {
      if (typeof distance === 'number') throw new Error('Linux scroll accepts { pixels }, not pages.');
      if (distance && (!Number.isFinite(distance.pixels) || distance.pixels <= 0)) throw new Error('pixels must be a positive finite number.');
      await act(target, undefined, (located) => call('scroll', { ...base(), ...located, direction, ...(distance ? { pixels: distance.pixels } : {}) }));
    },
    scrollIntoView: async (target: Target, options: { timeoutMs?: number } = {}) => {
      await act(target, options.timeoutMs, async (located) => {
        if ('coordinates' in located) throw new Error('scrollIntoView needs an element.');
        await call('scroll_into_view', { ...base(), ...located });
      });
    },
    selectText: async (target: Target, text: string, options: { prefix?: string; suffix?: string; selectionType?: string } = {}) => {
      await act(target, undefined, async (located) => {
        if ('coordinates' in located) throw new Error('selectText needs an element.');
        await call('select_text', { ...base(), ...located, text, ...options });
      });
    },
    setValue: async (target: Target, value: string | number | boolean, options: { timeoutMs?: number } = {}) => {
      return await act(target, options.timeoutMs, async (located) => {
        if ('coordinates' in located) throw new Error('setValue needs an element (ID or query), not coordinates.');
        return await call('set_value', { ...base(), ...located, value });
      }, 'edit');
    },
    paste: async (text: string, options?: { format?: string }) => {
      if (options?.format !== undefined && options.format !== 'text') throw new Error('Linux paste supports only text format.');
      await call('type_text', { ...base(), text });
    },
    pressKey: async (key: string, options: { durationMs?: number; repeat?: number } = {}) => {
      if (options.durationMs !== undefined && (!Number.isSafeInteger(options.durationMs) || options.durationMs < 0)) throw new Error('durationMs must be a non-negative safe integer.');
      await call('press_key', { ...base(), key, ...options });
    },
    typeCharacters: async (text: string) => {
      const result = await call('type_characters', { ...base(), text });
      return { charactersSent: result.charactersSent as number };
    },
    typeText: async (text: string, target?: Target, options: { timeoutMs?: number } = {}) => {
      if (target === undefined || target === null) {
        await call('type_text', { ...base(), text });
        return;
      }
      await act(target, options.timeoutMs, async (located) => {
        if ('coordinates' in located) {
          await call('click', { ...base(), ...located });
          await call('type_text', { ...base(), text });
        } else {
          await call('type_text', { ...base(), text, ...located });
        }
      }, 'edit');
    },
    performSecondaryAction: async (target: Target, action: string) => {
      await act(target, undefined, async (located) => {
        if ('coordinates' in located) throw new Error('performSecondaryAction needs an element.');
        await call('secondary', { ...base(), ...located, action });
      });
    },
    getBounds: async (target: Target) => await call('bounds', { ...base(), elementId: await elementId(target) }),
    chooseFiles: async (paths: string | string[], options: { trigger?: Target; timeoutMs?: number } = {}) => {
      let trigger: Record<string, unknown> = {};
      if (options.trigger !== undefined) {
        const located = await locate(options.trigger);
        trigger = 'coordinates' in located ? { triggerCoordinates: located.coordinates } : { triggerElementId: located.elementId };
      }
      const result = await call('choose_files', { ...base(), paths, timeoutMs: options.timeoutMs, ...trigger });
      write(`Chose ${result.files.length} file(s)${result.dialog ? ` in “${result.dialog}”` : ''}.`, 'cua.state');
      return { files: result.files as string[], dialog: result.dialog as string };
    },
    dropFiles: async (paths: string | string[], target: Target, options: { timeoutMs?: number } = {}) => {
      const located = await locate(target, options.timeoutMs);
      const result = await call('drop_files', { ...base(), paths, ...located });
      write(`Dropped ${result.files.length} file(s).`, 'cua.state');
      return { files: result.files as string[] };
    },
    activate: async () => { await call('activate', base()); },
  };
  const initial = await readTree();
  emitState('null', initial, { emit: options.emit });
  return app;
}
