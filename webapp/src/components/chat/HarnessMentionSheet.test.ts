import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import HarnessMentionSheet from './HarnessMentionSheet.vue'
import type { MentionCandidate } from '@opencuria/chat-core/harnessMentions'
import { nth } from '@/components/queries.fixtures'

function fileCandidate(index: number): MentionCandidate {
  return {
    kind: 'file',
    label: `f${String(index)}.ts`,
    insert: `file:/workspace/f${String(index)}.ts`,
  }
}

describe('HarnessMentionSheet', () => {
  it('shows the plugin a skill suggestion comes from', () => {
    const wrapper = mount(HarnessMentionSheet, {
      props: {
        candidates: [
          { kind: 'skill', label: 'Lint rules', insert: 'skill-1', detail: 'Team tools' },
          fileCandidate(1),
        ],
        activeIndex: 0,
      },
    })
    const options = wrapper.findAll('[data-testid="composer-mention-option"]')
    expect(nth(options, 0).text()).toContain('Lint rules')
    expect(nth(options, 0).text()).toContain('Team tools')
    expect(nth(options, 1).text()).toBe('f1.ts')
  })
})
