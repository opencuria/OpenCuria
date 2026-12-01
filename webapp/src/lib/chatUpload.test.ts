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
