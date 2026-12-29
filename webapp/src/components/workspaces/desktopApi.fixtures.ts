/** Stand-in for the desktop endpoints of `@/services/workspaces.api` in desktop panel tests. */
import { vi } from 'vitest'

export const getDesktopStatus = vi.fn()
export const startDesktop = vi.fn()
export const stopDesktop = vi.fn()
export const renewDesktop = vi.fn()
export const takeDesktopControl = vi.fn()
export const releaseDesktopControl = vi.fn()
export const writeDesktopClipboard = vi.fn()
export const readDesktopClipboard = vi.fn()
