import { describe, expect, it } from 'vitest'

import { fileToBase64, getDroppedFiles, isFileDrag } from './chatUpload'

describe('chatUpload', () => {
  it('detects file drags and extracts dropped files', () => {
    expect(isFileDrag({ dataTransfer: { types: ['Files'] } })).toBe(true)
    expect(isFileDrag({ dataTransfer: { types: ['text/plain'] } })).toBe(false)
    expect(isFileDrag({ dataTransfer: null })).toBe(false)
    expect(isFileDrag({})).toBe(false)

    const file = new File(['x'], 'x.txt')
    expect(getDroppedFiles({ dataTransfer: { files: [file] } })).toEqual([file])
    expect(getDroppedFiles({ dataTransfer: { files: [] } })).toEqual([])
    expect(getDroppedFiles({})).toEqual([])
  })

  it('encodes every byte of a file as base64', async () => {
    const bytes = new Uint8Array([0, 1, 127, 128, 254, 255])
    expect(await fileToBase64(new File([bytes], 'b.bin'))).toBe('AAF/gP7/')
    expect(await fileToBase64(new File(['hi'], 'h.txt'))).toBe('aGk=')
    expect(await fileToBase64(new File([], 'empty'))).toBe('')
  })
})
