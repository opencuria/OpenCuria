import { afterEach, describe, expect, it, vi } from 'vitest'

import { present } from '@/components/queries.fixtures'
import { get } from './api'
import { requests, stubFetch } from './api.fixtures'
import {
  connectOAuthService,
  createCredential,
  deleteCredential,
  disconnectOAuthCredential,
  getPublicKey,
  listCredentialServices,
  listCredentials,
  listOrganizationCredentialServices,
  reconnectOAuthCredential,
  toggleOrganizationCredentialService,
  updateCredential,
} from './credentials.api'

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('credentials API', () => {
  it('includes cookies when starting OAuth without changing the policy of other requests', async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockImplementation(() => Promise.resolve(new Response('{}')))
    vi.stubGlobal('fetch', fetchMock)

    await connectOAuthService('service/id', { name: 'Notion', organization_credential: false })
    await reconnectOAuthCredential('credential/id', 'Notion')
    await get('/health/')

    expect(
      fetchMock.mock.calls.map(([url, init]) => [url, init?.method, init?.credentials]),
    ).toEqual([
      ['/api/v1/credential-services/service%2Fid/oauth/connect/', 'POST', 'include'],
      ['/api/v1/credentials/credential%2Fid/oauth/reconnect/', 'POST', 'include'],
      ['/api/v1/health/', 'GET', 'same-origin'],
    ])
    expect(
      fetchMock.mock.calls.slice(0, 2).map(([, init]) => JSON.parse(present(init).body as string)),
    ).toEqual([{ name: 'Notion', organization_credential: false }, { name: 'Notion' }])
  })

  it('manages credentials and organization services over their routes', async () => {
    const fetchMock = stubFetch([])
    await listCredentials()
    await createCredential({ service_id: 'svc', value: 'secret', organization_credential: false })
    await updateCredential('c/1', { name: 'Renamed' })
    await getPublicKey('c/1')
    await listCredentialServices()
    await listOrganizationCredentialServices()
    await toggleOrganizationCredentialService('svc/1', false)
    expect(requests(fetchMock)).toEqual([
      ['/api/v1/credentials/', 'GET'],
      ['/api/v1/credentials/', 'POST'],
      ['/api/v1/credentials/c%2F1/', 'PATCH'],
      ['/api/v1/credentials/c%2F1/public-key/', 'GET'],
      ['/api/v1/credential-services/', 'GET'],
      ['/api/v1/org-credential-services/', 'GET'],
      ['/api/v1/org-credential-services/svc%2F1/activation/', 'POST'],
    ])
  })

  it('removes credentials and OAuth grants', async () => {
    const fetchMock = stubFetch(null, 204)
    await deleteCredential('c/1')
    await disconnectOAuthCredential('c/1')
    expect(requests(fetchMock)).toEqual([
      ['/api/v1/credentials/c%2F1/', 'DELETE'],
      ['/api/v1/credentials/c%2F1/oauth/disconnect/', 'DELETE'],
    ])
  })

  it('reconnects without a new name and rejects a refused connect', async () => {
    const fetchMock = stubFetch({})
    await reconnectOAuthCredential('c1')
    expect(present(fetchMock.mock.calls[0]?.[1]).body).toBe('{}')
    stubFetch({ detail: 'Service disabled', code: 'disabled' }, 409)
    await expect(
      connectOAuthService('svc', { organization_credential: true }),
    ).rejects.toMatchObject({ status: 409, message: 'Service disabled' })
  })
})
