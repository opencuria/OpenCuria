import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'

import HarnessWorkRow from './HarnessWorkRow.vue'
import type { HarnessPart } from '@opencuria/chat-core/harness'
import { requestHarnessPartDetailKey } from '@/lib/harnessPartDetail'

vi.mock('@/components/common/LoadingSpinner.vue', () => ({
  default: { template: '<span class="loading-stub" />' },
}))

vi.mock('./HarnessMarkdown.vue', () => ({
  default: {
    props: ['text', 'compact'],
    template: '<div class="markdown-stub">{{ text }}</div>',
  },
}))

function makePart(overrides: Partial<HarnessPart> = {}): HarnessPart {
  return {
    id: 'part-1',
    session_id: 'session-1',
    type: 'tool',
    state: 'completed',
    tool: 'read',
    title: 'Read index.ts',
    output: 'export const x = 1',
    ...overrides,
  }
}

describe('HarnessWorkRow', () => {
  it('does not request detail until an unopened grouped row expands', async () => {
    const request = vi.fn().mockResolvedValue(true)
    const wrapper = mount(HarnessWorkRow, {
      props: { grouped: true, part: makePart({ detail_loaded: false, output: '' }) },
      global: { provide: { [requestHarnessPartDetailKey as symbol]: request } },
    })
    expect(request).not.toHaveBeenCalled()
    await wrapper.get('[data-slot="collapsible-trigger"]').trigger('click')
    expect(request).toHaveBeenCalledWith('session-1', 'part-1')
  })

  it('expands a standalone tool row to show the tool detail', async () => {
    const wrapper = mount(HarnessWorkRow, {
      props: { part: makePart() },
    })

    expect(wrapper.text()).not.toContain('export const x = 1')
    await wrapper.get('[data-slot="collapsible-trigger"]').trigger('click')
    expect(wrapper.get('[data-testid="tool-detail-read"]').text()).toContain('export const x = 1')
  })

  it('keeps error tools collapsed until the user explicitly expands them', async () => {
    const request = vi.fn().mockResolvedValue(true)
    const wrapper = mount(HarnessWorkRow, {
      props: {
        part: makePart({
          state: 'error',
          title: 'Read missing.ts',
          output: 'Tool failed',
          detail_loaded: false,
          display: { tool: 'read', summary: 'Read missing.ts' },
        }),
      },
      global: { provide: { [requestHarnessPartDetailKey as symbol]: request } },
    })

    expect(wrapper.find('[data-testid="tool-detail-read"]').exists()).toBe(false)
    expect(request).not.toHaveBeenCalled()
    await wrapper.get('[data-slot="collapsible-trigger"]').trigger('click')
    expect(request).toHaveBeenCalledWith('session-1', 'part-1')
  })

  it('selects dedicated memory and image generation details and generic native details', async () => {
    const cases = [
      {
        part: makePart({ tool: 'memory', output: 'memory output' }),
        detail: 'tool-detail-memory',
      },
      {
        part: makePart({ tool: 'image_generation', output: 'image output' }),
        detail: 'tool-detail-image-generation',
      },
      {
        part: makePart({ tool: 'websearch', output: 'search output' }),
        detail: 'tool-detail-default',
      },
      {
        part: makePart({ tool: 'tool_call', output: 'call output' }),
        detail: 'tool-detail-default',
      },
    ]

    for (const testCase of cases) {
      const wrapper = mount(HarnessWorkRow, { props: { part: testCase.part } })
      await wrapper.get('[data-slot="collapsible-trigger"]').trigger('click')
      expect(wrapper.find(`[data-testid="${testCase.detail}"]`).exists()).toBe(true)
      wrapper.unmount()
    }
  })
})
