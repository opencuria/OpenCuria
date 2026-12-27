import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useSignOut } from './useSignOut'

const auth = {
  logout: vi.fn(() => Promise.resolve()),
  logoutEverywhere: vi.fn(() => Promise.resolve()),
}
vi.mock('@/stores/auth', () => ({ useAuthStore: () => auth }))

const assign = vi.fn()

beforeEach(() => {
  vi.clearAllMocks()
  vi.stubGlobal('window', { location: { assign } })
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('useSignOut', () => {
  it('signs this device out, then loads the login page anew', async () => {
    auth.logout.mockImplementationOnce(() => {
      expect(assign).not.toHaveBeenCalled()
      return Promise.resolve()
    })
    await useSignOut().signOut()
    expect(auth.logoutEverywhere).not.toHaveBeenCalled()
    expect(assign).toHaveBeenCalledExactlyOnceWith('/login')
  })

  it('signs out everywhere the same way', async () => {
    await useSignOut().signOutEverywhere()
    expect(auth.logoutEverywhere).toHaveBeenCalledOnce()
    expect(auth.logout).not.toHaveBeenCalled()
    expect(assign).toHaveBeenCalledExactlyOnceWith('/login')
  })

  it('stays when signing out everywhere fails', async () => {
    auth.logoutEverywhere.mockRejectedValueOnce(new Error('offline'))
    await expect(useSignOut().signOutEverywhere()).rejects.toThrow('offline')
    expect(assign).not.toHaveBeenCalled()
  })
})
