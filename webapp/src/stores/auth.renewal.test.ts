/** A page opened with an expired access token while the server cannot renew it. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { STORED, readStored, writeStored } from '@/lib/browserStorage'
import { useAuthStore } from './auth'

const user = {
  id: 7,
  email: 'ada@example.test',
  first_name: 'Ada',
  last_name: 'L',
  is_instance_admin: false,
  has_password: true,
}

function answer(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.useFakeTimers()
  writeStored(STORED.user, JSON.stringify(user))
  writeStored(STORED.accessToken, 'expired')
  writeStored(STORED.refreshToken, 'refresh-1')
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

it.each([
  ['throttles the renewal', () => Promise.resolve(answer(429, { detail: 'Too many requests' }))],
  ['has no database', () => Promise.resolve(answer(500, { detail: 'Internal error' }))],
  ['is behind a gateway only', () => Promise.resolve(answer(502, {}))],
  ['is not reachable', () => Promise.reject(new TypeError('Failed to fetch'))],
])('keeps the session of a server that %s, and goes on with it', async (_name, refuse) => {
  let isAway = true
  const tokens = { access_token: 'access-2', refresh_token: 'refresh-2' }
  vi.stubGlobal(
    'fetch',
    vi.fn((url: string, init: RequestInit) => {
      if (url.endsWith('/auth/refresh/'))
        return isAway ? refuse() : Promise.resolve(answer(200, tokens))
      const isRenewed = new Headers(init.headers).get('Authorization') === 'Bearer access-2'
      return Promise.resolve(
        isRenewed
          ? answer(200, { ...user, organizations: [] })
          : answer(401, { detail: 'Expired' }),
      )
    }),
  )
  const auth = useAuthStore()
  void auth.initialize()
  await vi.advanceTimersByTimeAsync(60_000)
  expect(auth.initialized).toBe(true)
  expect(auth.isAuthenticated).toBe(true)
  expect(auth.user).toEqual(user)
  expect(readStored(STORED.refreshToken)).toBe('refresh-1')

  isAway = false
  await auth.fetchMe()
  expect(readStored(STORED.refreshToken)).toBe('refresh-2')
})
