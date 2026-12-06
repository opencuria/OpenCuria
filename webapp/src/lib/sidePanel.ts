import { STORED, readStored, writeStored } from '@/lib/browserStorage'
import { isRecord } from '@opencuria/chat-core/records'

export const DEFAULT_PANEL_WIDTH = 400
export const MIN_PANEL_WIDTH = 320
/** Largest share of the viewport the side panel may occupy. */
export const MAX_PANEL_VIEWPORT_FRACTION = 3 / 5

const SIDE_PANEL_TABS = ['git', 'desktop', 'terminal', 'files'] as const
export type SidePanelTab = (typeof SIDE_PANEL_TABS)[number]

function isPanelTab(value: unknown): value is SidePanelTab {
  return SIDE_PANEL_TABS.some((tab) => tab === value)
}

/** @internal Exported for its tests. */
export const DEFAULT_PANEL_TAB: SidePanelTab = 'terminal'

/**
 * Clamp a side-panel width between the minimum and 3/5 of the viewport.
 */
export function clampPanelWidth(width: number, viewportWidth: number): number {
  if (!Number.isFinite(width)) return DEFAULT_PANEL_WIDTH
  const viewportCap = Math.floor(Math.max(viewportWidth, 0) * MAX_PANEL_VIEWPORT_FRACTION)
  const maxWidth = Math.max(MIN_PANEL_WIDTH, viewportCap)
  return Math.min(maxWidth, Math.max(MIN_PANEL_WIDTH, Math.round(width)))
}

/**
 * Read the persisted panel width, falling back to the default.
 */
export function loadPanelWidth(): number {
  try {
    const raw = readStored(STORED.sidePanelWidth)
    if (raw == null) return DEFAULT_PANEL_WIDTH
    const parsed = Number(raw)
    if (!Number.isFinite(parsed)) return DEFAULT_PANEL_WIDTH
    return clampPanelWidth(parsed, window.innerWidth)
  } catch {
    return DEFAULT_PANEL_WIDTH
  }
}

/**
 * Persist a clamped panel width for later sessions.
 */
export function savePanelWidth(width: number): void {
  try {
    const clamped = clampPanelWidth(width, window.innerWidth)
    writeStored(STORED.sidePanelWidth, String(clamped))
  } catch {
    // Ignore quota / private-mode failures.
  }
}

export interface SidePanelState {
  isOpen: boolean
  activeTab: SidePanelTab
}

/**
 * Read the persisted panel visibility and active tab.
 */
export function loadPanelState(): SidePanelState {
  const fallback: SidePanelState = { isOpen: false, activeTab: DEFAULT_PANEL_TAB }
  try {
    const raw = readStored(STORED.sidePanelState)
    if (raw == null) return fallback
    const parsed: unknown = JSON.parse(raw)
    const { activeTab, isOpen }: Record<string, unknown> = isRecord(parsed) ? parsed : {}
    return {
      isOpen: isOpen === true,
      activeTab: isPanelTab(activeTab) ? activeTab : DEFAULT_PANEL_TAB,
    }
  } catch {
    return fallback
  }
}

/**
 * Persist the panel visibility and active tab for later sessions.
 */
export function savePanelState(state: SidePanelState): void {
  try {
    writeStored(STORED.sidePanelState, JSON.stringify(state))
  } catch {
    // Ignore quota / private-mode failures.
  }
}
