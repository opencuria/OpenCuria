import { afterEach, describe, expect, it, vi } from 'vitest'
import { STORED, writeStored } from '@/lib/browserStorage'
import { ApiRequestError } from '@opencuria/client/api'
import {
  createHarnessSession,
  listHarnessEngines,
  listHarnessParts,
  notifyProviderAccountsChanged,
  sendHarnessMessage,
} from './harness.api'

const config = vi.hoisted(() => ({ apiBaseUrl: '/api/v1' }))
vi.mock('./config', () => ({ getConfig: () => config }))

afterEach(() => {
  vi.restoreAllMocks()
  config.apiBaseUrl = '/api/v1'
})

describe('web bindings for the shared harness API', () => {
  it('keeps browser credentials and resolves the current server, token and organization per call', async () => {
    writeStored(STORED.accessToken, 'web-token')
    writeStored(STORED.activeOrganization, 'org-1')
    const fetch = vi
      .spyOn(globalThis, 'fetch')
      .mockImplementation(() =>
        Promise.resolve(new Response(JSON.stringify({ id: 'session-1' }), { status: 200 })),
      )

    await createHarnessSession('workspace/id', {
      prompt: 'hello',
      harness_id: 'codex',
      model: 'chatgpt/gpt-6.1-sol',
      reasoning_effort: 'ultra',
    })
    expect(fetch).toHaveBeenLastCalledWith(
      '/api/v1/workspaces/workspace%2Fid/harness/sessions/',
      expect.objectContaining({
        method: 'POST',
        credentials: 'same-origin',
        body: JSON.stringify({
          prompt: 'hello',
          harness_id: 'codex',
          model: 'chatgpt/gpt-6.1-sol',
          reasoning_effort: 'ultra',
        }),
        headers: expect.objectContaining({
          Authorization: 'Bearer web-token',
          'X-Organization-Id': 'org-1',
        }),
      }),
    )

    config.apiBaseUrl = '/curia/api/v1'
    writeStored(STORED.accessToken, 'new-token')
    writeStored(STORED.activeOrganization, 'org-2')
    const controller = new AbortController()
    await listHarnessParts('session-1', controller.signal)
    expect(fetch).toHaveBeenLastCalledWith(
      '/curia/api/v1/harness/sessions/session-1/timeline',
      expect.objectContaining({
        method: 'GET',
        credentials: 'same-origin',
        signal: expect.any(AbortSignal),
        headers: expect.objectContaining({
          Authorization: 'Bearer new-token',
          'X-Organization-Id': 'org-2',
        }),
      }),
    )
  })

  it('preserves structured API failures for store and view error handling', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(
        JSON.stringify({ detail: 'Workspace is transitioning', code: 'workspace_busy' }),
        { status: 409 },
      ),
    )
    await expect(sendHarnessMessage('session-1', { prompt: 'continue' })).rejects.toMatchObject({
      constructor: ApiRequestError,
      status: 409,
      code: 'workspace_busy',
      message: 'Workspace is transitioning',
    })
  })

  it('shares the engine list between concurrent callers until a connection changes', async () => {
    const answers: ((response: Response) => void)[] = []
    const fetch = vi
      .spyOn(globalThis, 'fetch')
      .mockImplementation(() => new Promise((resolve) => answers.push(resolve)))
    const engines = (connected: boolean) =>
      new Response(JSON.stringify([{ id: 'codex', connected }]))
    const first = listHarnessEngines()
    const second = listHarnessEngines()
    notifyProviderAccountsChanged()
    const afterChange = listHarnessEngines()
    await vi.waitFor(() => {
      expect(fetch).toHaveBeenCalledTimes(2)
    })
    answers[0]?.(engines(false))
    await expect(first).resolves.toEqual([{ id: 'codex', connected: false }])
    await expect(second).resolves.toEqual([{ id: 'codex', connected: false }])
    // The settled older request does not end the sharing of the newer one.
    const whileLoading = listHarnessEngines()
    answers[1]?.(engines(true))
    await expect(afterChange).resolves.toEqual([{ id: 'codex', connected: true }])
    await expect(whileLoading).resolves.toEqual([{ id: 'codex', connected: true }])
    expect(fetch).toHaveBeenCalledTimes(2)
  })

  it('asks for the engines again after an answer or a failure', async () => {
    const fetch = vi
      .spyOn(globalThis, 'fetch')
      .mockImplementationOnce(() =>
        Promise.resolve(new Response(JSON.stringify({ detail: 'Not found' }), { status: 404 })),
      )
      .mockImplementation(() => Promise.resolve(new Response('[]')))
    await expect(listHarnessEngines()).rejects.toMatchObject({ status: 404 })
    await expect(listHarnessEngines()).resolves.toEqual([])
    await expect(listHarnessEngines()).resolves.toEqual([])
    expect(fetch).toHaveBeenCalledTimes(3)
  })
})
