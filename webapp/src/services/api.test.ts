import { afterEach, describe, expect, it, vi } from 'vitest'
import { AUTH_KEYS } from '@/lib/authStorage'
import { ApiRequestError } from '@opencuria/client/api'
import { get, post, postDuringClipboardGesture } from './api'
import { connectOAuthService, reconnectOAuthCredential } from './credentials.api'

afterEach(() => {
  vi.unstubAllGlobals()
  localStorage.clear()
  sessionStorage.clear()
})

it('includes cookies when starting OAuth without changing the policy of other requests', async () => {
  const fetchMock = vi.fn<typeof fetch>().mockImplementation(async () => new Response('{}'))
  vi.stubGlobal('fetch', fetchMock)

  await connectOAuthService('service/id', { name: 'Notion', organization_credential: false })
  await reconnectOAuthCredential('credential/id', 'Notion')
  await get('/ordinary/')

  expect(fetchMock.mock.calls.map(([url, init]) => [url, init?.method, init?.credentials])).toEqual(
    [
      ['/api/v1/credential-services/service%2Fid/oauth/connect/', 'POST', 'include'],
      ['/api/v1/credentials/credential%2Fid/oauth/reconnect/', 'POST', 'include'],
      ['/api/v1/ordinary/', 'GET', 'same-origin'],
    ],
  )
  expect(
    fetchMock.mock.calls.slice(0, 2).map(([, init]) => JSON.parse(init!.body as string)),
  ).toEqual([{ name: 'Notion', organization_credential: false }, { name: 'Notion' }])
})

describe('synchronous clipboard-gesture requests', () => {
  it.each([
    ['denied', 401, '{"detail":"private error"}', undefined],
    ['HTTP failure', 503, '{"detail":"private error"}', undefined],
    ['network failure', 0, '', new Error('network internals')],
    ['malformed response', 200, '{not json', undefined],
  ])('does not retry after %s', (_kind, status, responseText, sendError) => {
    localStorage.setItem(AUTH_KEYS.refreshToken, 'refresh-token')
    const xhr = {
      status,
      responseText,
      open: vi.fn(),
      setRequestHeader: vi.fn(),
      send: sendError
        ? vi.fn(() => {
            throw sendError
          })
        : vi.fn(),
    }
    const FrameXHR = vi.fn(function XMLHttpRequest() {
      return xhr
    })
    const frame = { XMLHttpRequest: FrameXHR } as unknown as Window
    const fetchMock = vi.fn<typeof fetch>()
    vi.stubGlobal('fetch', fetchMock)

    if (_kind === 'denied' || _kind === 'HTTP failure') {
      expect(() =>
        postDuringClipboardGesture(
          '/workspaces/ws-1/desktop/clipboard/read/',
          { copy_selection: true },
          frame,
        ),
      ).toThrow(ApiRequestError)
    } else {
      expect(() =>
        postDuringClipboardGesture(
          '/workspaces/ws-1/desktop/clipboard/read/',
          { copy_selection: true },
          frame,
        ),
      ).toThrow()
    }
    expect(FrameXHR).toHaveBeenCalledOnce()
    expect(xhr.send).toHaveBeenCalledOnce()
    expect(fetchMock).not.toHaveBeenCalled()
    expect(localStorage.getItem(AUTH_KEYS.refreshToken)).toBe('refresh-token')
  })
})

describe('abortable requests', () => {
  it('passes a signal through initial and post-refresh retry fetches', async () => {
    localStorage.setItem(AUTH_KEYS.refreshToken, 'refresh-token')
    const controller = new AbortController()
    const response = (status: number, data: unknown): Response =>
      ({
        ok: status >= 200 && status < 300,
        status,
        json: async () => data,
      }) as Response
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(response(401, { detail: 'expired' }))
      .mockResolvedValueOnce(
        response(200, { access_token: 'new-access', refresh_token: 'new-refresh' }),
      )
      .mockResolvedValueOnce(response(200, { ok: true }))
    vi.stubGlobal('fetch', fetchMock)

    await expect(post('/desktop/', { intent_revision: 3 }, controller.signal)).resolves.toEqual({
      ok: true,
    })

    const signal = fetchMock.mock.calls[0]?.[1]?.signal
    expect(signal).toBeInstanceOf(AbortSignal)
    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      '/api/v1/desktop/',
      expect.objectContaining({ signal, credentials: 'same-origin' }),
    )
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      '/api/v1/auth/refresh/',
      expect.objectContaining({ credentials: 'same-origin' }),
    )
    expect(fetchMock).toHaveBeenNthCalledWith(
      3,
      '/api/v1/desktop/',
      expect.objectContaining({ signal, credentials: 'same-origin' }),
    )
  })
})

it('clears question drafts on confirmed authentication expiry', async () => {
  const location = { href: 'http://localhost/workspaces' }
  const storage = window.sessionStorage
  vi.stubGlobal('window', { location, sessionStorage: storage })
  sessionStorage.setItem('question-input:test', 'private draft')
  sessionStorage.setItem('chat-input-test', 'unrelated draft')
  localStorage.setItem(AUTH_KEYS.refreshToken, 'expired-refresh-token')
  const fetchMock = vi.fn().mockResolvedValue({ status: 401 })
  vi.stubGlobal('fetch', fetchMock)

  await expect(get('/ordinary/')).rejects.toMatchObject({ status: 401 })

  expect(fetchMock).toHaveBeenNthCalledWith(2, '/api/v1/auth/refresh/', expect.any(Object))
  expect(sessionStorage.getItem('question-input:test')).toBeNull()
  expect(sessionStorage.getItem('chat-input-test')).toBe('unrelated draft')
  expect(location.href).toBe('/login')
})
