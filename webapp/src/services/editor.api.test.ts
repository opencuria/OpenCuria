import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiUrl, type UntypedCallOptions } from '@opencuria/client/restContract'
import { get, put } from './api'
import { readEditorFile, saveEditorFile } from './editor.api'

vi.mock('./api', () => ({ get: vi.fn(), put: vi.fn() }))

const file = { path: '/workspace/a.txt', content: 'text', revision: 'sha256-1' }

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(get).mockResolvedValue(file)
  vi.mocked(put).mockResolvedValue(file)
})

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

  it('returns only the payload fields the runner protocol defines', async () => {
    vi.mocked(get).mockResolvedValueOnce({ ...file, exists: false, extra: 1 })
    await expect(readEditorFile('ws', file.path)).resolves.toEqual({ ...file, exists: false })
    await expect(saveEditorFile('ws', file.path, 'text', 'sha256-0')).resolves.toEqual(file)
  })

  it.each([
    ['no object', null],
    ['a missing revision', { path: file.path, content: 'text' }],
    ['a non-boolean exists flag', { ...file, exists: 'yes' }],
  ])('rejects a response with %s', async (_case, body) => {
    vi.mocked(get).mockResolvedValueOnce(body)
    await expect(readEditorFile('ws', file.path)).rejects.toThrow('Unexpected editor file response')
  })
})
