import { describe, expect, it } from 'vitest'
import { withEntryOpen } from './expandedEntries'

describe('withEntryOpen', () => {
  it('adds an opened entry and removes a closed one', () => {
    expect(withEntryOpen(['a'], 'b', true)).toEqual(['a', 'b'])
    expect(withEntryOpen(['a', 'b'], 'a', false)).toEqual(['b'])
    expect(withEntryOpen([], 'x', false)).toEqual([])
  })
})
