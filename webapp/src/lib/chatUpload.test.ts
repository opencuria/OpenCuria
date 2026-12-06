import { describe, expect, it, vi, afterEach } from 'vitest'

import { getDroppedFiles, isFileDrag } from './chatUpload'
import {
  appendUploadMentions,
  hasUploadMention,
  sanitizeUploadFilename,
} from '@opencuria/chat-core/chatUploads'
describe('chatUpload', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('sanitizes upload filenames', () => {
    expect(sanitizeUploadFilename('my file (1).png')).toBe('my_file__1_.png')
    expect(sanitizeUploadFilename('a/b.txt')).toBe('a_b.txt')
    expect(sanitizeUploadFilename('')).toBe('upload')
    expect(sanitizeUploadFilename('.')).toBe('upload')
    expect(sanitizeUploadFilename('..')).toBe('upload')
    expect(sanitizeUploadFilename('  notes.md  ')).toBe('notes.md')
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

  it('detects file drags and extracts dropped files', () => {
    expect(isFileDrag({ dataTransfer: { types: ['Files'] } })).toBe(true)
    expect(isFileDrag({ dataTransfer: { types: ['text/plain'] } })).toBe(false)
    expect(isFileDrag({})).toBe(false)

    const file = new File(['x'], 'x.txt')
    expect(getDroppedFiles({ dataTransfer: { files: [file] } })).toEqual([file])
    expect(getDroppedFiles({})).toEqual([])
  })
})
