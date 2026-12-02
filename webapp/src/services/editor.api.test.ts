import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiUrl, type UntypedCallOptions } from '@opencuria/client/restContract'
import { get, put } from './api'
import { readEditorFile, saveEditorFile } from './editor.api'

vi.mock('./api', () => ({ get: vi.fn(), put: vi.fn() }))

beforeEach(() => vi.clearAllMocks())

/** The request URL and options of the first call of a mocked transport method. */
function sent(method: typeof get | typeof put) {
  const call: unknown[] = vi.mocked(method).mock.calls[0] ?? []
  const [path, options = {}] = call as [string, UntypedCallOptions | undefined]
  return { url: apiUrl(path, options), ...options }
}

describe('editor API', () => {
  it('encodes file paths and forwards cancellation on complete reads', async () => {
    const signal = new AbortController().signal
    await readEditorFile('workspace/id', '/workspace/hello # ?.txt', signal)
    expect(sent(get)).toMatchObject({
      url: '/workspaces/workspace%2Fid/files/content/?path=%2Fworkspace%2Fhello+%23+%3F.txt',
      signal,
    })
  })

  it('requires the loaded revision when saving exact UTF-8 content', async () => {
    await saveEditorFile('ws', '/workspace/a.txt', 'Ä\r\nnext', 'sha256-before')
    expect(sent(put)).toMatchObject({
      url: '/workspaces/ws/files/content/',
      body: { path: '/workspace/a.txt', content: 'Ä\r\nnext', expected_revision: 'sha256-before' },
    })
  })
})
