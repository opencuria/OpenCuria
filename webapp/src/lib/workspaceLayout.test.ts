import { afterEach, describe, expect, it, vi } from 'vitest'

import { STORED, readStored, writeStored } from './browserStorage'
import {
  MIN_NAVIGATION_WIDTH,
  loadChatSide,
  loadSidebarWidth,
  maxSidebarWidth,
  saveLayoutPreference,
} from './workspaceLayout'

/** The narrowest workspace content the side panels leave (workspaceLayout.ts). */
const MIN_WORKSPACE_CONTENT_WIDTH = 400

afterEach(() => {
  vi.restoreAllMocks()
})

function storageFails(): void {
  vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
    throw new DOMException('Storage disabled', 'SecurityError')
  })
  vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
    throw new DOMException('Storage disabled', 'SecurityError')
  })
}

describe('workspaceLayout', () => {
  it('docks the chat on the right unless left was stored', () => {
    expect(loadChatSide()).toBe('right')
    writeStored(STORED.chatSide, 'left')
    expect(loadChatSide()).toBe('left')
    writeStored(STORED.chatSide, 'top')
    expect(loadChatSide()).toBe('right')
  })

  it('restores a stored width only when it is a number above the minimum', () => {
    const key = STORED.navigationWidth
    expect(loadSidebarWidth(key, 256, MIN_NAVIGATION_WIDTH)).toBe(256)
    writeStored(key, '300.6')
    expect(loadSidebarWidth(key, 256, MIN_NAVIGATION_WIDTH)).toBe(301)
    writeStored(key, '100')
    expect(loadSidebarWidth(key, 256, MIN_NAVIGATION_WIDTH)).toBe(256)
    writeStored(key, 'wide')
    expect(loadSidebarWidth(key, 256, MIN_NAVIGATION_WIDTH)).toBe(256)
    writeStored(key, 'Infinity')
    expect(loadSidebarWidth(key, 256, MIN_NAVIGATION_WIDTH)).toBe(256)
  })

  it('saves preferences as text', () => {
    saveLayoutPreference(STORED.leftChatWidth, 420)
    expect(readStored(STORED.leftChatWidth)).toBe('420')
  })

  it('keeps working when browser storage is unavailable', () => {
    storageFails()
    expect(loadChatSide()).toBe('right')
    expect(loadSidebarWidth(STORED.navigationWidth, 256, MIN_NAVIGATION_WIDTH)).toBe(256)
    expect(() => {
      saveLayoutPreference(STORED.chatSide, 'left')
    }).not.toThrow()
  })

  it('leaves room for the content and the opposite panel', () => {
    expect(maxSidebarWidth(1600, 300, 240)).toBe(1600 - 300 - MIN_WORKSPACE_CONTENT_WIDTH)
    expect(maxSidebarWidth(800, 300, 240)).toBe(240)
  })
})
