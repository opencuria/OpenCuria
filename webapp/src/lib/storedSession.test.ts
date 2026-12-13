import { describe, expect, it } from 'vitest'

import { STORED, readStored, writeStored } from './browserStorage'
import {
  accessToken,
  activeOrganizationId,
  clearStoredAuth,
  refreshToken,
  storeTokens,
  storedUserId,
} from './storedSession'

describe('storedSession', () => {
  it('stores and reads the token pair and the organization', () => {
    expect(accessToken()).toBeNull()
    storeTokens({ access_token: 'a1', refresh_token: 'r1' })
    expect(accessToken()).toBe('a1')
    expect(refreshToken()).toBe('r1')
    writeStored(STORED.activeOrganization, 'org-1')
    expect(activeOrganizationId()).toBe('org-1')
  })

  it('reads the stored user id as text, empty when absent or unreadable', () => {
    expect(storedUserId()).toBe('')
    writeStored(STORED.user, JSON.stringify({ id: 7, email: 'a@b' }))
    expect(storedUserId()).toBe('7')
    writeStored(STORED.user, JSON.stringify({ id: 'u-1' }))
    expect(storedUserId()).toBe('u-1')
    writeStored(STORED.user, JSON.stringify({ email: 'no id' }))
    expect(storedUserId()).toBe('')
    writeStored(STORED.user, '{not json')
    expect(storedUserId()).toBe('')
  })

  it('forgets the whole session and nothing else', () => {
    storeTokens({ access_token: 'a1', refresh_token: 'r1' })
    for (const stored of [STORED.activeOrganization, STORED.user, STORED.organizations])
      writeStored(stored, 'x')
    writeStored(STORED.theme, 'dark')
    clearStoredAuth()
    for (const stored of [
      STORED.accessToken,
      STORED.refreshToken,
      STORED.activeOrganization,
      STORED.user,
      STORED.organizations,
    ])
      expect(readStored(stored)).toBeNull()
    expect(readStored(STORED.theme)).toBe('dark')
  })
})
