import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiRequestError } from '@opencuria/client/api'
import { FILE_TRANSFER_MAX_BYTES } from '@opencuria/chat-core/workspaceFiles'

import { readEditorFile } from '@/services/editor.api'
import {
  makeFileLink,
  resetWorkspaceFiles,
  workspaceFiles,
} from '@/services/workspaceFiles.fixtures'
import { applyDocumentRead, readDocument } from './documents'
import { emptyDocument } from './model'

vi.mock('@/services/editor.api', () => ({ readEditorFile: vi.fn() }))
vi.mock('@/services/workspaceFiles', () => import('@/services/workspaceFiles.fixtures'))

const signal = new AbortController().signal

beforeEach(() => {
  resetWorkspaceFiles()
  vi.mocked(readEditorFile).mockReset()
})

/** Read `path` and apply the result to a fresh document. */
async function opened(path: string) {
  const document = emptyDocument('ws', path)
  applyDocumentRead(document, await readDocument(document, signal))
  return document
}

describe('readDocument', () => {
  it('reads text files through the editor API with their revision', async () => {
    vi.mocked(readEditorFile).mockResolvedValueOnce({
      path: '/workspace/a.ts',
      content: 'hé',
      revision: 'r1',
    })
    const document = await opened('/workspace/a.ts')
    expect(readEditorFile).toHaveBeenCalledWith('ws', '/workspace/a.ts', signal)
    expect(document).toMatchObject({
      content: 'hé',
      savedContent: 'hé',
      revision: 'r1',
      size: 3,
      readOnly: false,
      mediaType: 'text',
      isBinary: false,
    })
  })

  it('streams images and PDFs from a fresh signed link without the editor API', async () => {
    const document = await opened('/workspace/logo.PNG')
    expect(readEditorFile).not.toHaveBeenCalled()
    expect(workspaceFiles().forget).toHaveBeenCalledWith('ws', '/workspace/logo.PNG')
    expect(workspaceFiles().readBytes).not.toHaveBeenCalled()
    expect(document).toMatchObject({
      mediaType: 'image',
      mimeType: 'image/png',
      contentUrl: 'https://files.test/content/workspace/logo.PNG',
      readOnly: true,
      revision: null,
      isBinary: true,
    })
    workspaceFiles().link.mockResolvedValueOnce(makeFileLink('/workspace/doc.pdf'))
    expect(await opened('/workspace/doc.pdf')).toMatchObject({
      mediaType: 'pdf',
      mimeType: 'application/pdf',
      contentUrl: 'https://files.test/content/workspace/doc.pdf',
    })
  })

  it('previews refused text files as read-only UTF-8 when they hold text', async () => {
    vi.mocked(readEditorFile).mockRejectedValue(
      new ApiRequestError(413, 'Too large', 'file_too_large'),
    )
    workspaceFiles().readBytes.mockResolvedValueOnce({
      link: makeFileLink('/workspace/big.log'),
      bytes: new TextEncoder().encode('first lines'),
      truncated: true,
    })
    expect(await opened('/workspace/big.log')).toMatchObject({
      content: 'first lines',
      mediaType: 'text',
      mimeType: 'text/plain',
      readOnly: true,
      truncated: true,
      previewBytes: 11,
      contentUrl: '',
    })
  })

  it('shows binary content as binary', async () => {
    vi.mocked(readEditorFile).mockRejectedValue(new ApiRequestError(415, 'Binary', 'binary_file'))
    workspaceFiles().readBytes.mockResolvedValueOnce({
      link: makeFileLink('/workspace/a.bin'),
      bytes: new Uint8Array([0x7f, 0x45, 0x00]),
      truncated: false,
    })
    expect(await opened('/workspace/a.bin')).toMatchObject({ mediaType: 'binary', content: '' })
    workspaceFiles().readBytes.mockResolvedValueOnce({
      link: makeFileLink('/workspace/b.bin'),
      bytes: new Uint8Array([0xff, 0xfe, 0x41]),
      truncated: false,
    })
    expect(await opened('/workspace/b.bin')).toMatchObject({ mediaType: 'binary', isBinary: true })
    // Files beyond the transfer limit never download a preview.
    workspaceFiles().link.mockResolvedValueOnce(
      makeFileLink('/workspace/huge.png', { size: FILE_TRANSFER_MAX_BYTES + 1 }),
    )
    workspaceFiles().readBytes.mockClear()
    expect(await opened('/workspace/huge.png')).toMatchObject({ mediaType: 'binary' })
    expect(workspaceFiles().readBytes).not.toHaveBeenCalled()
  })

  it('rethrows other editor API failures', async () => {
    vi.mocked(readEditorFile).mockRejectedValueOnce(
      new ApiRequestError(404, 'Missing', 'not_found'),
    )
    await expect(readDocument(emptyDocument('ws', '/workspace/a.ts'), signal)).rejects.toThrow(
      'Missing',
    )
    expect(workspaceFiles().link).not.toHaveBeenCalled()
  })

  it('keeps the preview URL of an unchanged version', () => {
    const link = makeFileLink('/workspace/a.png', { kind: 'image', size: 10, modifiedAt: 5 })
    const document = {
      ...emptyDocument('ws', '/workspace/a.png'),
      contentUrl: 'old-url',
      size: 10,
      modifiedAt: 5,
    }
    applyDocumentRead(document, { kind: 'preview', link, text: null })
    expect(document.contentUrl).toBe('old-url')
    applyDocumentRead(document, {
      kind: 'preview',
      link: { ...link, modifiedAt: 6, contentUrl: 'new-url' },
      text: null,
    })
    expect(document.contentUrl).toBe('new-url')
  })

  it('stops when the read is aborted', async () => {
    const controller = new AbortController()
    workspaceFiles().link.mockImplementationOnce(() => {
      controller.abort()
      return Promise.resolve(makeFileLink('/workspace/a.png'))
    })
    await expect(
      readDocument(emptyDocument('ws', '/workspace/a.png'), controller.signal),
    ).rejects.toThrow()
  })
})
