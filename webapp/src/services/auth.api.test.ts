import { afterEach, describe, expect, it, vi } from 'vitest'

import { requestBody, requests, stubFetch } from './api.fixtures'
import {
  changePassword,
  createApiKey,
  deleteApiKey,
  endAllSessions,
  checkPasswordReset,
  endSession,
  exchangeSsoCode,
  forgotPassword,
  getAuthProviders,
  getMe,
  listApiKeyPermissions,
  listApiKeys,
  listSessions,
  login,
  logout,
  refresh,
  resetPassword,
  updateApiKey,
  updateProfile,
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

  it('asks for reset links, checks them and sets passwords through them', async () => {
    const fetchMock = stubFetch({ email: 'me@example.com' })
    await forgotPassword('me@example.com')
    await expect(checkPasswordReset('tok')).resolves.toEqual({ email: 'me@example.com' })
    await resetPassword({ token: 'tok', new_password: 'new-pass' })
    expect(requests(fetchMock)).toEqual([
      ['/api/v1/auth/password/forgot/', 'POST'],
      ['/api/v1/auth/password/reset/check/', 'POST'],
      ['/api/v1/auth/password/reset/', 'POST'],
    ])
    expect(requestBody(fetchMock)).toEqual({ email: 'me@example.com' })
    expect(requestBody(fetchMock, 1)).toEqual({ token: 'tok' })
    expect(requestBody(fetchMock, 2)).toEqual({ token: 'tok', new_password: 'new-pass' })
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

  it('manages the signed-in account and its devices', async () => {
    const fetchMock = stubFetch([])
    await updateProfile({ first_name: 'Ada' })
    await changePassword({ current_password: 'old', new_password: 'new' })
    await listSessions()
    expect(requests(fetchMock)).toEqual([
      ['/api/v1/auth/me/', 'PATCH'],
      ['/api/v1/auth/password/', 'POST'],
      ['/api/v1/auth/sessions/', 'GET'],
    ])
    expect(requestBody(fetchMock)).toEqual({ first_name: 'Ada' })
    expect(requestBody(fetchMock, 1)).toEqual({ current_password: 'old', new_password: 'new' })
    const endMock = stubFetch(null, 204)
    await endSession('s/1')
    await endAllSessions()
    await logout()
    expect(requests(endMock)).toEqual([
      ['/api/v1/auth/sessions/s%2F1/', 'DELETE'],
      ['/api/v1/auth/sessions/', 'DELETE'],
      ['/api/v1/auth/logout/', 'POST'],
    ])
  })
})
