import { describe, expect, it } from 'vitest'
import { reactive } from 'vue'

import { filterRecord, omitKeys } from './records'

describe('filterRecord', () => {
  it('keeps the accepted entries in a new record', () => {
    const record = { a: 1, b: 2, c: 3 }
    const kept = filterRecord(record, (value, key) => value > 1 && key !== 'c')
    expect(kept).toEqual({ b: 2 })
    expect(record).toEqual({ a: 1, b: 2, c: 3 })
  })

  it('reads reactive records', () => {
    const record = reactive<Record<string, string>>({ a: 'x', b: 'y' })
    expect(filterRecord(record, (value) => value === 'y')).toEqual({ b: 'y' })
  })
})

describe('omitKeys', () => {
  it('drops the given keys and ignores unknown ones', () => {
    expect(omitKeys({ a: 1, b: 2, c: 3 }, 'a', 'c', 'missing')).toEqual({ b: 2 })
  })

  it('copies the record when no key is given', () => {
    const record = { a: 1 }
    const copy = omitKeys(record)
    expect(copy).toEqual(record)
    expect(copy).not.toBe(record)
  })
})
