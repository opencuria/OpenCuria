/** Desktop windows and installed apps: matching, lines and lookup by query. */

import { setTimeout as sleep } from 'node:timers/promises';
import type { Native, Write } from './protocol.js';
import { describe, textMatches, type Pattern } from './tree.js';

export type WindowInfo = { id: number; app: string; title?: string; focused?: boolean; modal?: boolean; window_type?: string; transient_for?: number };
export type WindowQuery = string | RegExp | { windowId?: number; app?: Pattern; title?: Pattern; type?: string; modal?: boolean };
export type AppInfo = { id: string; displayName: string; windows?: WindowInfo[] };

const POPUP_WINDOWS = new Set(['menu', 'popup_menu', 'dropdown_menu', 'combo', 'tooltip', 'notification', 'dnd']);

export function windowMatches(window: WindowInfo, query: WindowQuery): boolean {
  if (typeof query === 'string' || query instanceof RegExp) {
    return textMatches(query, `${window.app}\n${window.title ?? ''}`);
  }
  if (query.windowId !== undefined && window.id !== query.windowId) return false;
  if (query.app !== undefined && !textMatches(query.app, window.app)) return false;
  if (query.title !== undefined && !textMatches(query.title, window.title ?? '')) return false;
  if (query.type !== undefined && window.window_type !== query.type) return false;
  if (query.modal !== undefined && !!window.modal !== query.modal) return false;
  return true;
}

/** The only window, or the only focused one among several. */
export function single(list: WindowInfo[]): WindowInfo | undefined {
  if (list.length === 1) return list[0];
  const focused = list.filter((window) => window.focused);
  return focused.length === 1 ? focused[0] : undefined;
}

export function windowLine(window: WindowInfo): string {
  const states = [window.window_type && window.window_type !== 'normal' ? window.window_type : '', window.modal ? 'modal' : '', window.focused ? 'focused' : ''].filter(Boolean);
  return `${window.id} ${window.app}${window.title ? ` “${window.title}”` : ''}${states.length ? ` (${states.join(', ')})` : ''}`;
}

export function appLine(app: AppInfo): string {
  const open = app.windows?.length ? ` — open: ${app.windows.map((window) => window.id).join(', ')}` : '';
  return `${app.displayName} (${app.id.replace(/\.desktop$/, '')})${open}`;
}

/** Window inventory and lookup that launches an installed app when no window matches. */
export function createWindows(native: Native, write: Write) {
  async function windows(): Promise<WindowInfo[]> {
    return (await native('windows')).items as WindowInfo[];
  }

  async function resolveWindow(target: unknown, timeoutMs = 0, launch = true): Promise<WindowInfo> {
    if (target && typeof target === 'object' && !(target instanceof RegExp) && 'windowId' in target) {
      const id = (target as { windowId: unknown }).windowId;
      if (!Number.isSafeInteger(id) || (id as number) <= 0) throw new Error('getApp requires { windowId } from listWindows(), an app name, or { app, title }.');
      const found = (await windows()).find((window) => window.id === id);
      if (!found) throw new Error(`Window ${id} is unavailable.`);
      return found;
    }
    if (!(typeof target === 'string' || target instanceof RegExp || (target && typeof target === 'object'))) {
      throw new Error('getApp requires an app name, a RegExp, { windowId }, or { app, title }.');
    }
    const query = target as WindowQuery;
    const deadline = Date.now() + timeoutMs;
    let launched = false;
    while (true) {
      const all = await windows();
      let matching = all.filter((window) => windowMatches(window, query));
      // An open menu or popover is a window of the app too, but not the one meant.
      if (matching.length > 1) {
        const main = matching.filter((window) => !POPUP_WINDOWS.has(window.window_type ?? 'normal'));
        if (main.length) matching = main;
      }
      if (matching.length === 1) return matching[0];
      if (matching.length > 1) {
        throw new Error(`Several windows match ${describe(query)}; pass { windowId } or a title:\n${matching.slice(0, 12).map(windowLine).join('\n')}`);
      }
      // A title names one existing window: launching cannot produce it.
      if (launch && !launched && (typeof query === 'string' || (typeof query === 'object' && !(query instanceof RegExp) && typeof query.app === 'string' && query.title === undefined && query.windowId === undefined))) {
        const name = String(typeof query === 'string' ? query : (query as { app: string }).app).toLowerCase();
        const apps = (await native('apps')).items as AppInfo[];
        const candidates = apps.filter((app) => app.displayName.toLowerCase() === name || app.id.toLowerCase().replace(/\.desktop$/, '') === name);
        const loose = candidates.length ? candidates : apps.filter((app) => app.displayName.toLowerCase().includes(name));
        // An installed app's own windows (their class can differ from its name).
        const running = (loose.length === 1 ? loose[0].windows ?? [] : []).filter((window) => all.some((open) => open.id === window.id));
        if (running.length === 1) return all.find((open) => open.id === running[0].id) as WindowInfo;
        if (running.length > 1) {
          throw new Error(`Several windows of ${loose[0].displayName} are open; pass { windowId } or a title:\n${running.slice(0, 12).map(windowLine).join('\n')}`);
        }
        if (loose.length > 1 && !all.some((window) => windowMatches(window, query))) {
          throw new Error(`Several installed apps match ${describe(query)}; pass the exact name:\n${loose.slice(0, 10).map((app) => `${app.displayName} (${app.id})`).join('\n')}`);
        }
        if (loose.length === 1) {
          // An app that waits for an answer (crash recovery, a modal question)
          // refuses to start again: hand the agent that dialog instead.
          const words = loose[0].displayName.toLowerCase().split(/\W+/).filter((word) => word.length >= 4);
          const waiting = async () => {
            const open = await windows();
            const related = (window: WindowInfo) => words.some((word) => `${window.title ?? ''} ${window.app}`.toLowerCase().includes(word));
            const classes = new Set(open.filter(related).map((window) => window.app));
            const dialogs = open.filter((window) => (window.window_type === 'dialog' || window.modal) && (related(window) || classes.has(window.app)));
            const dialog = single(dialogs);
            if (!dialog) return undefined;
            write(`[${loose[0].displayName} is waiting for a dialog; bound to it: ${windowLine(dialog)}. Answer it, then call getApp again for the main window.]`, 'cua.state');
            return dialog;
          };
          try {
            await native('launch_app', { app: loose[0].id });
          } catch (error) {
            const dialog = await waiting();
            if (dialog) return dialog;
            throw error;
          }
          launched = true;
          const launchDeadline = Date.now() + 20000;
          const before = new Set(all.map((window) => window.id));
          let candidate: WindowInfo | undefined;
          while (Date.now() < launchDeadline) {
            await sleep(250);
            // Launchers (exo-open, flatpak, scripts) start programs whose
            // windows carry another name: take the one new window then.
            const fresh = (await windows()).filter((window) => !before.has(window.id) && ['normal', 'dialog'].includes(window.window_type ?? 'normal'));
            const own = fresh.filter((window) => windowMatches(window, query) || window.app.toLowerCase().includes(name) || name.includes(window.app.toLowerCase()));
            const next = single(own) ?? (Date.now() > launchDeadline - 18500 ? single(fresh) : undefined);
            // Apps with a start or splash window replace it right away: only a
            // window that is still there a moment later is the app's window.
            if (next && candidate?.id === next.id) {
              // A question the app asks first (settings apps' main windows are
              // dialogs too, but belong to no other window).
              if (next.modal || (next.window_type === 'dialog' && next.transient_for)) {
                write(`[${loose[0].displayName} opened with a dialog; bound to it: ${windowLine(next)}. Answer it, then call getApp again for the main window.]`, 'cua.state');
              }
              return next;
            }
            candidate = next;
            if (next) await sleep(600);
          }
          const dialog = await waiting();
          if (dialog) return dialog;
          throw new Error(`Launched ${loose[0].displayName}, but no window appeared within 20 s.`);
        }
      }
      if (Date.now() >= deadline) {
        throw new Error(`No open window matches ${describe(query)}. Open windows:\n${all.slice(0, 20).map(windowLine).join('\n') || '(none)'}`);
      }
      await sleep(200);
    }
  }

  return { windows, resolveWindow };
}
