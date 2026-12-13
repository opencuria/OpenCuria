import { afterEach, describe, expect, it, vi } from 'vitest'

import { requestBody, requests, stubFetch } from './api.fixtures'
import {
  createApiKey,
  deleteApiKey,
  exchangeSsoCode,
  getAuthProviders,
  getMe,
  listApiKeyPermissions,
  listApiKeys,
  login,
  refresh,
  updateApiKey,
} from './auth.api'

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('auth API', () => {
  it('signs in, refreshes and exchanges SSO codes', async () => {
    const tokens = { access_token: 'a', refresh_token: 'r' }
    const fetchMock = stubFetch(tokens)
    await expect(login({ email: 'me@example.com', password: 'pw' })).resolves.toEqual(tokens)
    await refresh({ refresh_token: 'r' })
    await exchangeSsoCode({ code: 'c', redirect_uri: 'https://app.test/sso' })
    await getAuthProviders()
    await getMe()
    expect(requests(fetchMock)).toEqual([
      ['/api/v1/auth/login/', 'POST'],
      ['/api/v1/auth/refresh/', 'POST'],
      ['/api/v1/auth/sso/callback/', 'POST'],
      ['/api/v1/auth/providers/', 'GET'],
      ['/api/v1/auth/me/', 'GET'],
    ])
    expect(requestBody(fetchMock)).toEqual({ email: 'me@example.com', password: 'pw' })
    expect(requestBody(fetchMock, 1)).toEqual({ refresh_token: 'r' })
    expect(requestBody(fetchMock, 2)).toEqual({ code: 'c', redirect_uri: 'https://app.test/sso' })
  })

  it('rejects wrong credentials with the server message', async () => {
    stubFetch({ detail: 'Invalid email or password', code: 'invalid_credentials' }, 401)
    await expect(login({ email: 'me@example.com', password: 'no' })).rejects.toMatchObject({
      status: 401,
      message: 'Invalid email or password',
    })
  })

  it('manages the signed-in user API keys', async () => {
    const fetchMock = stubFetch([])
    await listApiKeys()
    await listApiKeyPermissions()
    await createApiKey({ name: 'CI', permissions: ['skills:read'] })
    await updateApiKey('k/1', ['skills:read'])
    const deleteMock = stubFetch(null, 204)
    await expect(deleteApiKey('k/1')).resolves.toBeUndefined()
    expect(requests(fetchMock)).toEqual([
      ['/api/v1/auth/api-keys/', 'GET'],
      ['/api/v1/auth/api-key-permissions/', 'GET'],
      ['/api/v1/auth/api-keys/', 'POST'],
      ['/api/v1/auth/api-keys/k%2F1/', 'PATCH'],
    ])
    expect(requestBody(fetchMock, 2)).toEqual({ name: 'CI', permissions: ['skills:read'] })
    expect(requestBody(fetchMock, 3)).toEqual({ permissions: ['skills:read'] })
    expect(requests(deleteMock)).toEqual([['/api/v1/auth/api-keys/k%2F1/', 'DELETE']])
  })
})
