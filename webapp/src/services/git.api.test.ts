import { afterEach, expect, it, vi } from 'vitest'
import { STORED, writeStored } from '@/lib/browserStorage'
import { ApiRequestError } from '@opencuria/client/api'
import { getGitRepos, readGitFileContent, runGitOperation } from './git.api'

afterEach(() => {
  vi.unstubAllGlobals()
})

it('uses the current web auth context and forwards editor cancellation through the shared client', async () => {
  const fetchMock = vi
    .fn<typeof fetch>()
    .mockImplementation(() => Promise.resolve(new Response('{}')))
  vi.stubGlobal('fetch', fetchMock)
  writeStored(STORED.accessToken, 'access-token')
  writeStored(STORED.activeOrganization, 'org-a')
  await getGitRepos('ws')

  writeStored(STORED.activeOrganization, 'org-b')
  const controller = new AbortController()
  fetchMock.mockImplementationOnce(() => new Promise(() => undefined))
  const pending = readGitFileContent(
    'ws',
    { repoPath: '/workspace/repo', path: 'a.txt', revision: 'index' },
    controller.signal,
  )
  const cancelled = expect(pending).rejects.toMatchObject({ name: 'AbortError' })

  expect(
    fetchMock.mock.calls.map(([, init]) => {
      const headers = new Headers(init?.headers)
      return [headers.get('Authorization'), headers.get('X-Organization-Id'), init?.credentials]
    }),
  ).toEqual([
    ['Bearer access-token', 'org-a', 'same-origin'],
    ['Bearer access-token', 'org-b', 'same-origin'],
  ])
  controller.abort()
  await cancelled
  expect(fetchMock.mock.lastCall?.[1]?.signal?.aborted).toBe(true)
})

it('propagates denied Git operations through the web error type', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ detail: 'Permission denied', code: 'permission_denied' }), {
        status: 403,
      }),
    ),
  )
  await expect(
    runGitOperation('ws', {
      operation: 'stage',
      repo_path: '/workspace/repo',
      paths: ['a.txt'],
    }),
  ).rejects.toMatchObject({
    constructor: ApiRequestError,
    status: 403,
    code: 'permission_denied',
  })
})
