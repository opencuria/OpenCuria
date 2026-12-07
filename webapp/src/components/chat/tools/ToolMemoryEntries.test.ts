import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import ToolMemoryEntries from './ToolMemoryEntries.vue'
import type { MemoryEntry } from './toolOutput'

function rows(entries: MemoryEntry[]): string[] {
  return mount(ToolMemoryEntries, { props: { title: 'Citations', entries } })
    .findAll('li')
    .map((row) => [row.get('code'), ...row.findAll('span, p')].map((part) => part.text()).join(' '))
}

describe('ToolMemoryEntries', () => {
  it('lists each entry with its line range and note', () => {
    const wrapper = mount(ToolMemoryEntries, {
      props: { title: 'Recalled', entries: [{ path: 'notes/plan.md', note: 'requested' }] },
    })
    expect(wrapper.text()).toContain('Recalled')
    expect(rows([{ path: 'a.md', lineStart: 4, lineEnd: 8, note: 'why' }])).toEqual([
      'a.md L4–L8 why',
    ])
  })

  it('collapses equal or one-sided ranges and omits missing ones', () => {
    expect(
      rows([
        { path: 'same.md', lineStart: 12, lineEnd: 12 },
        { path: 'start.md', lineStart: '3' },
        { path: 'end.md', lineEnd: 9 },
        { path: 'none.md' },
      ]),
    ).toEqual(['same.md L12', 'start.md L3', 'end.md L9', 'none.md'])
  })
})
