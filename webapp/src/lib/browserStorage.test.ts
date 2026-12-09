import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  STORED,
  STORED_FAMILIES,
  familyStorage,
  readStored,
  removeStored,
  removeStoredFamily,
  storedFamilyKey,
  writeStored,
} from './browserStorage'

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

/** A browser storage area in memory, to see which area a value went to. */
class MemoryStorage {
  private readonly items = new Map<string, string>()

  get length(): number {
    return this.items.size
  }

  key(index: number): string | null {
    return [...this.items.keys()][index] ?? null
  }

  getItem(key: string): string | null {
    return this.items.get(key) ?? null
  }

  setItem(key: string, value: string): void {
    this.items.set(key, value)
  }

  removeItem(key: string): void {
    this.items.delete(key)
  }

  entries(): Record<string, string> {
    return Object.fromEntries(this.items)
  }
}

describe('browserStorage', () => {
  it('reads, writes and removes values in their storage area', () => {
    writeStored(STORED.theme, 'dark')
    writeStored(STORED.ssoState, 'state-1')
    expect(readStored(STORED.theme)).toBe('dark')
    expect(readStored(STORED.ssoState)).toBe('state-1')
    // The same key in the other area is another value.
    expect(readStored({ area: 'local', key: STORED.ssoState.key })).toBeNull()
    expect(readStored({ area: 'session', key: STORED.theme.key })).toBeNull()
    removeStored(STORED.theme)
    expect(readStored(STORED.theme)).toBeNull()
  })

  it('keeps the session and UI state for good, the SSO state and drafts per tab', () => {
    const local = new MemoryStorage()
    const tab = new MemoryStorage()
    vi.stubGlobal('localStorage', local)
    vi.stubGlobal('sessionStorage', tab)
    writeStored(STORED.accessToken, 'access')
    writeStored(STORED.theme, 'dark')
    writeStored(STORED.ssoState, 'state-1')
    writeStored(storedFamilyKey(STORED_FAMILIES.workspaceDraft, 'd1'), '{}')
    expect(local.entries()).toEqual({
      'opencuria:access-token': 'access',
      'opencuria-theme': 'dark',
    })
    expect(tab.entries()).toEqual({
      'opencuria:sso-state': 'state-1',
      'opencuria:workspace-draft:d1': '{}',
    })
  })

  it('keeps every key unique so no two features share a value', () => {
    const keys = Object.values(STORED).map((stored) => `${stored.area}:${stored.key}`)
    expect(new Set(keys).size).toBe(keys.length)
    const prefixes = Object.values(STORED_FAMILIES).map((family) => family.prefix)
    for (const prefix of prefixes) {
      expect(keys.some((key) => key.split(':').slice(1).join(':').startsWith(prefix))).toBe(false)
    }
  })

  it('removes the values of a family, all or those whose suffix matches', () => {
    const family = STORED_FAMILIES.gitRepository
    writeStored(storedFamilyKey(family, 'ws-1'), '/workspace/a')
    writeStored(storedFamilyKey(family, 'ws-2'), '/workspace/b')
    writeStored(storedFamilyKey(family, 'ws-3'), '/workspace/c')
    writeStored(STORED.theme, 'light')
    removeStoredFamily(family, (suffix) => suffix === 'ws-2')
    expect(readStored(storedFamilyKey(family, 'ws-1'))).toBe('/workspace/a')
    expect(readStored(storedFamilyKey(family, 'ws-2'))).toBeNull()
    removeStoredFamily(family)
    expect(readStored(storedFamilyKey(family, 'ws-1'))).toBeNull()
    expect(readStored(storedFamilyKey(family, 'ws-3'))).toBeNull()
    expect(readStored(STORED.theme)).toBe('light')
  })

  it('serves a family as string storage and refuses foreign keys', () => {
    const storage = familyStorage(STORED_FAMILIES.chatInput)
    storage.setItem('chat-input-ws:s1', 'draft')
    expect(readStored({ area: 'session', key: 'chat-input-ws:s1' })).toBe('draft')
    expect(storage.getItem('chat-input-ws:s1')).toBe('draft')
    storage.removeItem('chat-input-ws:s1')
    expect(storage.getItem('chat-input-ws:s1')).toBeNull()
    expect(() => {
      storage.setItem('opencuria:access-token', 'x')
    }).toThrow('opencuria:access-token is not a chat-input- key')
    expect(readStored(STORED.accessToken)).toBeNull()
  })

  it('throws what the browser throws', () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('Quota exceeded', 'QuotaExceededError')
    })
    expect(() => {
      writeStored(STORED.theme, 'dark')
    }).toThrow('Quota exceeded')
  })
})
