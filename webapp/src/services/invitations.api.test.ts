import { afterEach, describe, expect, it, vi } from 'vitest'

import { requestBody, requests, stubFetch } from './api.fixtures'
import { acceptInvitation, previewInvitation, registerInvitation } from './invitations.api'

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('invitations API', () => {
  it('previews a link, registers through it and accepts it', async () => {
    const fetchMock = stubFetch({ organization_name: 'Acme' })
    await expect(previewInvitation('tok')).resolves.toEqual({ organization_name: 'Acme' })
    await registerInvitation({ token: 'tok', first_name: 'Pat', last_name: '', password: 'pw' })
    await acceptInvitation('tok')
    expect(requests(fetchMock)).toEqual([
      ['/api/v1/invitations/preview/', 'POST'],
      ['/api/v1/invitations/register/', 'POST'],
      ['/api/v1/invitations/accept/', 'POST'],
    ])
    expect(requestBody(fetchMock)).toEqual({ token: 'tok' })
    expect(requestBody(fetchMock, 1)).toEqual({
      token: 'tok',
      first_name: 'Pat',
      last_name: '',
      password: 'pw',
    })
    expect(requestBody(fetchMock, 2)).toEqual({ token: 'tok' })
  })

  it('rejects links that no longer work with their code', async () => {
    stubFetch({ detail: 'This link is invalid or has expired.', code: 'link_invalid' }, 404)
    await expect(previewInvitation('old')).rejects.toMatchObject({
      status: 404,
      code: 'link_invalid',
    })
  })
})
