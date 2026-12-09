import { beforeEach, describe, expect, it } from 'vitest'

import {
  DEFAULT_PANEL_WIDTH,
  MAX_PANEL_VIEWPORT_FRACTION,
  MIN_PANEL_WIDTH,
  clampPanelWidth,
  loadPanelState,
  loadPanelWidth,
} from './sidePanel'
import { writeStored, STORED } from '@/lib/browserStorage'

/** The side panel tab a workspace opens with (sidePanel.ts). */
const DEFAULT_PANEL_TAB = 'terminal'

describe('sidePanel', () => {
  beforeEach(() => {
    Object.defineProperty(window, 'innerWidth', { value: 1280, configurable: true })
  })

  it('clamps to the minimum width', () => {
    expect(clampPanelWidth(100, 1280)).toBe(MIN_PANEL_WIDTH)
  })

  it('clamps to three fifths of the viewport', () => {
    expect(clampPanelWidth(2000, 2000)).toBe(Math.floor(2000 * MAX_PANEL_VIEWPORT_FRACTION))
  })

  it('returns the default for non-finite values', () => {
    expect(clampPanelWidth(Number.NaN, 1280)).toBe(DEFAULT_PANEL_WIDTH)
  })

  it('falls back to the default for invalid stored values', () => {
    writeStored(STORED.sidePanelWidth, 'nope')
    expect(loadPanelWidth()).toBe(DEFAULT_PANEL_WIDTH)
  })

  it('clamps a stored width against the current viewport', () => {
    Object.defineProperty(window, 'innerWidth', { value: 800, configurable: true })
    writeStored(STORED.sidePanelWidth, '720')
    expect(loadPanelWidth()).toBe(480)
  })

  it('falls back to defaults for invalid stored state', () => {
    writeStored(STORED.sidePanelState, 'not-json')
    expect(loadPanelState()).toEqual({ isOpen: false, activeTab: DEFAULT_PANEL_TAB })
  })
})
