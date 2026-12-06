import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  STORED,
  STORED_FAMILIES,
  readStored,
  storedFamilyKey,
  writeStored,
} from '@/lib/browserStorage'
import { ApiRequestError } from '@opencuria/client/api'
import { get, post, postDuringClipboardGesture } from './api'
import { connectOAuthService, reconnectOAuthCredential } from './credentials.api'
import { present } from '@/components/queries.fixtures'

afterEach(() => {
  vi.unstubAllGlobals()
})

it('includes cookies when starting OAuth without changing the policy of other requests', async () => {
  const fetchMock = vi
    .fn<typeof fetch>()
    .mockImplementation(() => Promise.resolve(new Response('{}')))
  vi.stubGlobal('fetch', fetchMock)

  await connectOAuthService('service/id', { name: 'Notion', organization_credential: false })
  await reconnectOAuthCredential('credential/id', 'Notion')
  await get('/health/')

  expect(fetchMock.mock.calls.map(([url, init]) => [url, init?.method, init?.credentials])).toEqual(
    [
      ['/api/v1/credential-services/service%2Fid/oauth/connect/', 'POST', 'include'],
      ['/api/v1/credentials/credential%2Fid/oauth/reconnect/', 'POST', 'include'],
      ['/api/v1/health/', 'GET', 'same-origin'],
    ],
  )
  expect(
    fetchMock.mock.calls.slice(0, 2).map(([, init]) => JSON.parse(present(init).body as string)),
  ).toEqual([{ name: 'Notion', organization_credential: false }, { name: 'Notion' }])
})

describe('synchronous clipboard-gesture requests', () => {
  it.each([
    ['denied', 401, '{"detail":"private error"}', undefined],
    ['HTTP failure', 503, '{"detail":"private error"}', undefined],
    ['network failure', 0, '', new Error('network internals')],
    ['malformed response', 200, '{not json', undefined],
  ])('does not retry after %s', (_kind, status, responseText, sendError) => {
    writeStored(STORED.refreshToken, 'refresh-token')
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
    expect(readStored(STORED.refreshToken)).toBe('refresh-token')
  })
})

describe('abortable requests', () => {
  it('passes a signal through initial and post-refresh retry fetches', async () => {
    writeStored(STORED.refreshToken, 'refresh-token')
    const controller = new AbortController()
    const response = (status: number, data: unknown): Response =>
      ({
        ok: status >= 200 && status < 300,
        status,
        json: () => Promise.resolve(data),
      }) as Response
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(response(401, { detail: 'expired' }))
      .mockResolvedValueOnce(
        response(200, { access_token: 'new-access', refresh_token: 'new-refresh' }),
      )
      .mockResolvedValueOnce(response(200, { ok: true }))
    vi.stubGlobal('fetch', fetchMock)

    await expect(
      post('/workspaces/{workspace_id}/desktop/', {
        path: { workspace_id: 'ws-1' },
        body: { viewer_client_id: 'client-id', intent_revision: 3 },
        signal: controller.signal,
      }),
    ).resolves.toEqual({ ok: true })

    const signal = fetchMock.mock.calls[0]?.[1]?.signal
    expect(signal).toBeInstanceOf(AbortSignal)
    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      '/api/v1/workspaces/ws-1/desktop/',
      expect.objectContaining({ signal, credentials: 'same-origin' }),
    )
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      '/api/v1/auth/refresh/',
      expect.objectContaining({ credentials: 'same-origin' }),
    )
    expect(fetchMock).toHaveBeenNthCalledWith(
      3,
      '/api/v1/workspaces/ws-1/desktop/',
      expect.objectContaining({ signal, credentials: 'same-origin' }),
    )
  })
})

it('clears question drafts on confirmed authentication expiry', async () => {
  const location = { href: 'http://localhost/workspaces' }
  vi.stubGlobal('window', { location })
  const questionDraft = storedFamilyKey(STORED_FAMILIES.questionInput, 'test')
  const chatDraft = storedFamilyKey(STORED_FAMILIES.chatInput, 'test')
  writeStored(questionDraft, 'private draft')
  writeStored(chatDraft, 'unrelated draft')
  writeStored(STORED.refreshToken, 'expired-refresh-token')
  const fetchMock = vi.fn().mockResolvedValue({ status: 401 })
  vi.stubGlobal('fetch', fetchMock)

  await expect(get('/health/')).rejects.toMatchObject({ status: 401 })

  expect(fetchMock).toHaveBeenNthCalledWith(2, '/api/v1/auth/refresh/', expect.any(Object))
  expect(readStored(questionDraft)).toBeNull()
  expect(readStored(chatDraft)).toBe('unrelated draft')
  expect(location.href).toBe('/login')
})
