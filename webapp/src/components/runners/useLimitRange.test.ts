import { describe, expect, it } from 'vitest'
import { nextTick } from 'vue'
import { isLimitRangeValid, useLimitRange } from './useLimitRange'

describe('useLimitRange', () => {
  it('keeps minimum, default and maximum ordered', async () => {
    const range = useLimitRange(null, { min: 1, standard: 2, max: 8 })
    range.min = 4
    await nextTick()
    expect(range).toEqual({ min: 4, standard: 4, max: 8 })
    range.max = 3
    await nextTick()
    expect(range).toEqual({ min: 3, standard: 3, max: 3 })
    range.standard = 9
    await nextTick()
    expect(range.standard).toBe(3)
  })

  it('snaps to the step and ignores values that are not positive', async () => {
    const range = useLimitRange(256, { min: 1024, standard: 4096, max: 16384 })
    range.min = 1100
    await nextTick()
    expect(range.min).toBe(1024)
    range.min = 0
    await nextTick()
    expect(range.min).toBe(0)
    expect(isLimitRangeValid(range)).toBe(false)
    range.min = 512
    await nextTick()
    expect(isLimitRangeValid(range)).toBe(true)
  })

  it('starts at the initial values as given, off the step or out of order', async () => {
    const range = useLimitRange(256, { min: 1000, standard: 900, max: 3000 })
    await nextTick()
    expect(range).toEqual({ min: 1000, standard: 900, max: 3000 })
    range.max = 3100
    await nextTick()
    expect(range).toEqual({ min: 1000, standard: 900, max: 3072 })
  })
})
