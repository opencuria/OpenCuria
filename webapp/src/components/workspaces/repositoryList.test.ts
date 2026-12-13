import { describe, expect, it } from 'vitest'
import { withRepository } from './repositoryList'

describe('withRepository', () => {
  it('adds trimmed new repositories only', () => {
    expect(withRepository(['a'], ' b ')).toEqual(['a', 'b'])
    expect(withRepository(['a'], 'a')).toBeNull()
    expect(withRepository(['a'], '  ')).toBeNull()
  })
})
