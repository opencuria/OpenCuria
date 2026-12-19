/**
 * Module doubles the desktop session tests mock with, e.g.
 * `vi.mock('@/services/workspaces.api', async () => (await import('./desktopSessionModules.fixtures')).workspacesApiModule())`.
 * This module imports no doubled module statically, so mock factories may load it.
 */
import { vi } from 'vitest'

/** `@/services/workspaces.api` with the desktop calls mocked. */
export function workspacesApiModule() {
  return {
    getDesktopStatus: vi.fn(),
    startDesktop: vi.fn(),
    stopDesktop: vi.fn(),
    renewDesktop: vi.fn(),
    takeDesktopControl: vi.fn(),
    releaseDesktopControl: vi.fn(),
    writeDesktopClipboard: vi.fn(),
    readDesktopClipboard: vi.fn(),
    copyDesktopSelectionDuringGesture: vi.fn(),
  }
}

/** The notification calls the mocked `@/stores/notifications` records, shared with the assertions. */
export const desktopNotifications = { success: vi.fn(), error: vi.fn() }

/** `@/stores/notifications` returning {@link desktopNotifications}. */
export function notificationsStoreModule() {
  return { useNotificationStore: () => desktopNotifications }
}

/** `@/stores/clipboard` with copyToClipboard mocked. */
export async function clipboardStoreModule() {
  const actual = await vi.importActual<typeof import('@/stores/clipboard')>('@/stores/clipboard')
  return { ...actual, copyToClipboard: vi.fn() }
}
