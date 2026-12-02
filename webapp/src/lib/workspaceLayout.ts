import { STORED, readStored, writeStored, type StoredKey } from '@/lib/browserStorage'

/** @internal Exported for its tests. */
export const MIN_WORKSPACE_CONTENT_WIDTH = 400
export const MIN_NAVIGATION_WIDTH = 240
export const MIN_LEFT_CHAT_WIDTH = 280
export const DEFAULT_NAVIGATION_WIDTH = 256
export const COLLAPSED_NAVIGATION_WIDTH = 48

export type ChatSide = 'left' | 'right'

export function loadChatSide(): ChatSide {
  try {
    return readStored(STORED.chatSide) === 'left' ? 'left' : 'right'
  } catch {
    return 'right'
  }
}

export function loadSidebarWidth(key: StoredKey, fallback: number, minimum: number): number {
  try {
    const raw = readStored(key)
    const width = raw === null ? fallback : Number(raw)
    return Number.isFinite(width) && width >= minimum ? Math.round(width) : fallback
  } catch {
    return fallback
  }
}

export function saveLayoutPreference(key: StoredKey, value: string | number): void {
  try {
    writeStored(key, String(value))
  } catch {
    // Resizing and docking still work when browser storage is unavailable.
  }
}

/** Reserve space for the content and the opposite panel before resizing. */
export function maxSidebarWidth(viewport: number, opposite: number, minimum: number): number {
  return Math.max(minimum, viewport - opposite - MIN_WORKSPACE_CONTENT_WIDTH)
}
