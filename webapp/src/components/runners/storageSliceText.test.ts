import { describe, expect, it } from 'vitest'
import { sliceBytes, slicePercent } from './storageSliceText'

describe('storageSliceText', () => {
  it('formats shares of a known capacity', () => {
    expect(slicePercent(25, 200)).toBe('12.5%')
    expect(slicePercent(25, 0)).toBe('Unknown')
  })

  it('marks unmeasured slices as unknown or partial', () => {
    expect(sliceBytes({ key: 'a', label: 'A', bytes: 0, unknown: true })).toBe('Unknown')
    expect(sliceBytes({ key: 'a', label: 'A', bytes: 1024, unknown: true })).toMatch(/ · partial$/)
    expect(sliceBytes({ key: 'a', label: 'A', bytes: 1024 })).not.toMatch(/partial/)
  })
})
