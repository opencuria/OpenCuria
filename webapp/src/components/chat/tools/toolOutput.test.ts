import { describe, expect, it } from 'vitest'
import { isJsonRecord, memoryEntries, parseOutputRecord } from './toolOutput'

describe('toolOutput', () => {
  it('accepts only plain objects as records', () => {
    expect(isJsonRecord({ path: 'a' })).toBe(true)
    expect(isJsonRecord([])).toBe(false)
    expect(isJsonRecord(null)).toBe(false)
    expect(isJsonRecord('text')).toBe(false)
  })

  it('parses object output and rejects text, arrays and empty output', () => {
    expect(parseOutputRecord('{"status":"ok"}')).toEqual({ status: 'ok' })
    expect(parseOutputRecord('[1, 2]')).toBeNull()
    expect(parseOutputRecord('plain text')).toBeNull()
    expect(parseOutputRecord('')).toBeNull()
  })
  it('reads memory entries with optional lines and notes', () => {
    expect(
      memoryEntries([
        { path: 'notes.md', lineStart: 3, lineEnd: '5', note: 'setup' },
        { path: 'plain.md', lineStart: true },
        { path: ' ' },
        'not an entry',
      ]),
    ).toEqual([
      { path: 'notes.md', lineStart: 3, lineEnd: '5', note: 'setup' },
      { path: 'plain.md', lineStart: undefined, lineEnd: undefined, note: undefined },
    ])
    expect(memoryEntries({ path: 'x' })).toEqual([])
  })
})
