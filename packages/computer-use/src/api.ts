import { setTimeout as sleep } from 'node:timers/promises';
import { bindApp } from './app.js';
import { DOCUMENTATION, type Native, type Write } from './protocol.js';
import { describe, type ObservationOptions } from './tree.js';
import { appLine, createWindows, single, windowLine, windowMatches, type AppInfo, type WindowInfo, type WindowQuery } from './windows.js';

/** Adapt the public CUA contract to OpenCuria's run-owned native I/O service. */
export function createCua(native: Native, write: Write, emitImage: (value: Uint8Array) => Promise<void>, requestMeta: () => unknown = () => undefined) {
  let documented = false;
  let documentationRequest: unknown;
  function documentation() {
    if (!documented) {
      write(DOCUMENTATION, 'cua.core');
      documented = true;
      documentationRequest = requestMeta();
    }
  }
  const { windows, resolveWindow } = createWindows(native, write);

  async function inventory(op: string, options: ObservationOptions = {}) {
    documentation();
    const result = await native(op);
    const value = result.items ?? result;
    if (options.emit !== false) {
      const lines = op === 'windows' ? (value as WindowInfo[]).map(windowLine) : op === 'apps' ? (value as AppInfo[]).map(appLine) : [JSON.stringify(value)];
      write(lines.join('\n') || '(none)', 'cua.state');
    }
    return value;
  }

  async function getApp(target: unknown, options: { emit?: boolean } = {}) {
    documentation();
    return await bindApp({ native, write, emitImage, resolveWindow }, target, options);
  }

  return {
    getState: (options?: ObservationOptions) => inventory('inventory', options),
    listWindows: (options?: ObservationOptions) => inventory('windows', options),
    listApps: (options?: ObservationOptions) => inventory('apps', options),
    getApp,
    waitForWindow: async (query: WindowQuery, options: { timeoutMs?: number; emit?: boolean } = {}) => {
      documentation();
      const timeout = options.timeoutMs ?? 10000;
      const deadline = Date.now() + timeout;
      while (true) {
        const matching = (await windows()).filter((window) => windowMatches(window, query));
        if (matching.length) {
          // Of several, the focused one, else the newest (X ids grow per app).
          const chosen = single(matching) ?? [...matching].sort((a, b) => b.id - a.id)[0];
          if (options.emit !== false) write(windowLine(chosen) + (matching.length > 1 ? ` (of ${matching.length} matching windows: focused or newest)` : ''), 'cua.state');
          return chosen;
        }
        if (Date.now() >= deadline) throw new Error(`No window matching ${describe(query)} appeared within ${timeout} ms.`);
        await sleep(250);
      }
    },
    computer: {
      target: 'linux',
      launch_app: async (input: { app: string }) => { await native('launch_app', input); },
    },
    rewriteDocumentation: async () => {
      if (!documented) { documentation(); return; }
      const meta = requestMeta();
      if (meta == null || meta !== documentationRequest) {
        write(DOCUMENTATION, 'cua.core');
        documentationRequest = meta;
      }
    },
  };
}
