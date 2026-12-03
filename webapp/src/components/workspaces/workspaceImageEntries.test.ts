import { describe, expect, it } from 'vitest'
import { imageSelectEntries } from './workspaceImageEntries'

describe('imageSelectEntries', () => {
  it('lists no headings without images', () => {
    expect(imageSelectEntries({ definitions: [], captured: [] })).toEqual([])
  })
})
