import { describe, expect, it, vi, afterEach } from 'vitest'

import { fileToBase64, getDroppedFiles, isFileDrag } from './chatUpload'
import {
  appendUploadMentions,
  buildUploadMentionToken,
  CHAT_UPLOAD_DIR,
  hasUploadMention,
  sanitizeUploadFilename,
} from '@opencuria/chat-core/chatUploads'
describe('chatUpload', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('targets /workspace/.opencuria/user-uploaded', () => {
    expect(CHAT_UPLOAD_DIR).toBe('/workspace/.opencuria/user-uploaded')
  })

  it('sanitizes filenames like the historical chat upload', () => {
    expect(sanitizeUploadFilename('my file (1).png')).toBe('my_file__1_.png')
    expect(sanitizeUploadFilename('a/b.txt')).toBe('a_b.txt')
    expect(sanitizeUploadFilename('')).toBe('upload')
    expect(sanitizeUploadFilename('.')).toBe('upload')
    expect(sanitizeUploadFilename('..')).toBe('upload')
    expect(sanitizeUploadFilename('  notes.md  ')).toBe('notes.md')
  })

  it('builds @file: mention tokens with trailing space like the mention picker', () => {
    expect(buildUploadMentionToken('/workspace/.opencuria/user-uploaded/a.txt')).toBe(
      '@file:/workspace/.opencuria/user-uploaded/a.txt',
    )
    expect(appendUploadMentions('', ['/workspace/a.txt'])).toBe('@file:/workspace/a.txt ')
    expect(appendUploadMentions('hello', ['/workspace/a.txt', '/workspace/b.txt'])).toBe(
      'hello\n@file:/workspace/a.txt @file:/workspace/b.txt ',
    )
    expect(appendUploadMentions('hello', [])).toBe('hello')
  })

  it('never inserts the same @file: reference twice', () => {
    expect(hasUploadMention('@file:/workspace/a.txt ', '/workspace/a.txt')).toBe(true)
    expect(hasUploadMention('see @file:/workspace/a.txt', '/workspace/a.txt')).toBe(true)
    expect(hasUploadMention('@file:/workspace/a.txt', '/workspace/a.txt')).toBe(true)
    // Prefix paths must not count as a match.
    expect(hasUploadMention('@file:/workspace/a.txt.bak ', '/workspace/a.txt')).toBe(false)
    expect(hasUploadMention('', '/workspace/a.txt')).toBe(false)
    const once = appendUploadMentions('', ['/workspace/a.txt'])
    expect(appendUploadMentions(once, ['/workspace/a.txt'])).toBe(once)
    expect(appendUploadMentions(once, ['/workspace/a.txt', '/workspace/b.txt'])).toBe(
      `${once}\n@file:/workspace/b.txt `,
    )
  })

  it('encodes files as base64', async () => {
    const file = new File(['hi'], 'a.txt', { type: 'text/plain' })
    vi.spyOn(file, 'arrayBuffer').mockResolvedValue(new Uint8Array([104, 105]).buffer)
    expect(await fileToBase64(file)).toBe(btoa('hi'))
  })

  it('detects file drags and extracts dropped files', () => {
    const fileDrag = { dataTransfer: { types: ['Files'] } } as unknown as DragEvent
    const textDrag = { dataTransfer: { types: ['text/plain'] } } as unknown as DragEvent
    expect(isFileDrag(fileDrag)).toBe(true)
    expect(isFileDrag(textDrag)).toBe(false)
    expect(isFileDrag({} as DragEvent)).toBe(false)

    const file = new File(['x'], 'x.txt')
    const drop = { dataTransfer: { files: [file] } } as unknown as DragEvent
    expect(getDroppedFiles(drop)).toEqual([file])
    expect(getDroppedFiles({} as DragEvent)).toEqual([])
  })

})
