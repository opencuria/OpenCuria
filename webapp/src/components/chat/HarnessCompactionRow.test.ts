import { describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { HarnessPart } from '@opencuria/chat-core/harness'

import { requestHarnessPartDetailKey } from '@/lib/harnessPartDetail'
import HarnessCompactionRow from './HarnessCompactionRow.vue'

vi.mock('./HarnessMarkdown.vue', () => ({
  default: { props: ['text'], template: '<div data-testid="summary">{{ text }}</div>' },
}))

function compaction(overrides: Partial<HarnessPart> = {}): HarnessPart {
  return {
    id: 'part-1',
    session_id: 'session-1',
    type: 'compaction',
    state: 'completed',
    title: '',
    output: '',
    ...overrides,
  }
}

function mountRow(part: HarnessPart, request?: (session: string, id: string) => Promise<boolean>) {
  return mount(HarnessCompactionRow, {
    props: { part },
    global: { provide: request ? { [requestHarnessPartDetailKey as symbol]: request } : {} },
  })
}

async function expand(wrapper: ReturnType<typeof mountRow>) {
  await wrapper.get('[data-slot="collapsible-trigger"]').trigger('click')
}

describe('HarnessCompactionRow', () => {
  it('shows the summary from the output or the display data once expanded', async () => {
    const withOutput = mountRow(compaction({ output: 'Earlier work: tests fixed' }))
    expect(withOutput.find('[data-testid="summary"]').exists()).toBe(false)
    await expand(withOutput)
    expect(withOutput.get('[data-testid="summary"]').text()).toBe('Earlier work: tests fixed')

    const fromDisplay = mountRow(compaction({ display: { summary: 'From display' } }))
    await expand(fromDisplay)
    expect(fromDisplay.get('[data-testid="summary"]').text()).toBe('From display')
  })

  it('loads a summary that was not sent with the chat', async () => {
    let finish!: (loaded: boolean) => void
    const request = vi.fn(() => new Promise<boolean>((resolve) => (finish = resolve)))
    const wrapper = mountRow(compaction({ detail_loaded: false }), request)
    expect(request).not.toHaveBeenCalled()
    await expand(wrapper)
    expect(request).toHaveBeenCalledWith('session-1', 'part-1')
    expect(wrapper.find('[data-testid="harness-part-detail-loading"]').exists()).toBe(true)
    finish(true)
    await flushPromises()
    expect(wrapper.find('[data-testid="harness-part-detail-loading"]').exists()).toBe(false)
  })

  it('offers a retry when loading failed', async () => {
    const request = vi
      .fn<(session: string, id: string) => Promise<boolean>>()
      .mockRejectedValueOnce(new Error('Runner offline'))
      .mockResolvedValueOnce(true)
    const wrapper = mountRow(compaction({ detail_loaded: false }), request)
    await expand(wrapper)
    await flushPromises()
    expect(wrapper.text()).toContain('Runner offline')
    const retry = wrapper.findAll('button').find((button) => button.text() === 'Retry')
    await retry?.trigger('click')
    await flushPromises()
    expect(request).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).not.toContain('Runner offline')
  })
})
