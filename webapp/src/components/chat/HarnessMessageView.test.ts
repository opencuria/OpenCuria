import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount, type VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { getCurrentInstance, nextTick, reactive } from 'vue'

import HarnessMessageView from './HarnessMessageView.vue'
import HarnessMessageFooter from './HarnessMessageFooter.vue'
import type { HarnessMessage, HarnessPart, HarnessPartDelta } from '@opencuria/chat-core/harness'
import { applyPartDelta } from '@opencuria/chat-core/harnessReducer'
import { resetProviderCatalogCache } from '@/services/providerCatalog'
import { nth } from '@/components/queries.fixtures'

vi.mock('@/services/harness.api', async () => {
  const actual =
    await vi.importActual<typeof import('@/services/harness.api')>('@/services/harness.api')
  return {
    ...actual,
    listEngineModels: vi.fn().mockResolvedValue([]),
  }
})

vi.mock('@/components/common/LoadingSpinner.vue', () => ({
  default: { template: '<span class="loading-stub" />' },
}))

vi.mock('./HarnessMarkdown.vue', () => ({
  default: {
    props: ['text', 'compact', 'onPrimary'],
    template: '<div class="markdown-stub">{{ text }}</div>',
  },
}))

function makePart(overrides: Partial<HarnessPart> = {}): HarnessPart {
  return {
    id: 'part-1',
    session_id: 'session-1',
    type: 'text',
    state: 'completed',
    title: '',
    output: '',
    ...overrides,
  }
}

function makeAssistant(parts: HarnessPart[], extras: Partial<HarnessMessage> = {}): HarnessMessage {
  return {
    id: 'msg-1',
    session_id: 'session-1',
    role: 'assistant',
    content: parts
      .filter((part) => part.type === 'text')
      .map((part) => part.output)
      .join(''),
    parts,
    created_at: '2026-03-29T10:00:00.000Z',
    completed_at: '2026-03-29T10:05:11.000Z',
    ...extras,
  }
}

async function expandWorkedFor(wrapper: VueWrapper): Promise<void> {
  const trigger = wrapper.find(
    '[data-testid="harness-worked-for"] [data-slot="collapsible-trigger"]',
  )
  if (trigger.exists()) await trigger.trigger('click')
}

describe('HarnessMessageView', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    resetProviderCatalogCache()
  })

  it('paginates blocks while preserving order and bounds mounted rows', async () => {
    const parts = Array.from({ length: 161 }, (_, index) =>
      makePart({
        id: `steer-${String(index)}`,
        type: 'steer',
        output: `Instruction ${String(index)}`,
      }),
    )
    const wrapper = mount(HarnessMessageView, {
      props: { message: makeAssistant(parts) },
    })

    expect(wrapper.get('[data-testid="harness-page-status"]').text()).toContain('Page 1 of 3')
    expect(wrapper.findAll('[data-block-kind="steer"]')).toHaveLength(80)
    expect(wrapper.find('[data-part-id="steer-79"]').exists()).toBe(true)
    expect(wrapper.find('[data-part-id="steer-80"]').exists()).toBe(false)

    await wrapper.get('[data-testid="harness-page-next"]').trigger('click')
    expect(wrapper.get('[data-testid="harness-page-status"]').text()).toContain('Page 2 of 3')
    expect(wrapper.findAll('[data-block-kind="steer"]')).toHaveLength(80)
    expect(wrapper.find('[data-part-id="steer-80"]').exists()).toBe(true)
    expect(wrapper.find('[data-part-id="steer-160"]').exists()).toBe(false)

    await wrapper.get('[data-testid="harness-page-next"]').trigger('click')
    expect(wrapper.get('[data-testid="harness-page-status"]').text()).toContain('Page 3 of 3')
    expect(wrapper.findAll('[data-block-kind="steer"]')).toHaveLength(1)
    expect(wrapper.find('[data-part-id="steer-160"]').exists()).toBe(true)
    expect(wrapper.find('[data-part-id="steer-159"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="harness-page-next"]').element.hasAttribute('disabled')).toBe(
      true,
    )
  })

  it('wraps initial text plus a single tool in chronological order inside one card', async () => {
    const wrapper = mount(HarnessMessageView, {
      props: {
        message: makeAssistant([
          makePart({ id: 't1', type: 'text', output: 'Hello' }),
          makePart({
            id: 'tool-1',
            type: 'tool',
            tool: 'read',
            title: 'Read index.ts',
            output: 'ok',
          }),
          makePart({ id: 't2', type: 'text', output: 'Done' }),
        ]),
      },
    })

    const kinds = wrapper
      .findAll('[data-block-kind]')
      .map((node) => node.attributes('data-block-kind'))
    expect(kinds).toEqual(['workedFor', 'text'])
    expect(wrapper.get('[data-block-kind="workedFor"]').element.parentElement?.className).toContain(
      '[&>[data-block-kind=workedFor]]:-mb-0.5',
    )
    // Chronological order is preserved inside: initial text stays before the tool.
    await expandWorkedFor(wrapper)
    const inner = wrapper
      .get('[data-block-kind="workedFor"]')
      .findAll('[data-block-kind]')
      .map((node) => node.attributes('data-block-kind'))
    expect(inner).toEqual(['text', 'single'])
    const innerText = wrapper.get('[data-block-kind="workedFor"]').text()
    expect(innerText.indexOf('Hello')).toBeLessThan(innerText.indexOf('Read index.ts'))
    expect(wrapper.text()).toContain('Worked for 5m 11s')
    expect(wrapper.text()).toContain('Done')
  })

  it('shows Thinking while streaming with no parts', () => {
    const wrapper = mount(HarnessMessageView, {
      props: {
        streaming: true,
        message: makeAssistant([]),
      },
    })

    expect(wrapper.get('[data-testid="harness-thinking"]').text()).toBe('Thinking')
    expect(wrapper.text()).not.toContain('Agent is thinking')
  })

  it('opens the matching child session for adjacent subtasks', async () => {
    const wrapper = mount(HarnessMessageView, {
      props: {
        message: makeAssistant([
          makePart({
            id: 'sub-1',
            type: 'subtask',
            title: 'Explore renderer',
            meta: {
              agent: 'explore',
              subtask_id: 'sub-1',
              child_session_id: 'child-a',
            },
          }),
          makePart({
            id: 'sub-2',
            type: 'subtask',
            title: 'General research',
            meta: {
              agent: 'general',
              subtask_id: 'sub-2',
              child_session_id: 'child-b',
            },
          }),
        ]),
      },
    })

    await expandWorkedFor(wrapper)
    const rows = wrapper.findAll('[data-testid="harness-subtask-row"]')
    await nth(rows, 0).trigger('click')
    await nth(rows, 1).trigger('click')
    expect(wrapper.emitted('openSubtask')).toEqual([['child-a'], ['child-b']])
  })

  it('renders compaction as a collapsed divider, not a user bubble', () => {
    const wrapper = mount(HarnessMessageView, {
      props: {
        message: makeAssistant([
          makePart({ id: 't1', type: 'text', output: 'Hello' }),
          makePart({
            id: 'compact-1',
            type: 'compaction',
            title: 'Session compacted',
            output: '## Objective\n- secret summary',
          }),
        ]),
      },
    })

    expect(wrapper.find('[data-testid="harness-compaction-divider"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('Session compacted')
    expect(wrapper.text()).not.toContain('secret summary')
    expect(wrapper.find('pre').exists()).toBe(false)
    expect(
      wrapper.find('[data-testid="harness-compaction-divider"] svg.lucide-chevron-down').exists(),
    ).toBe(false)
  })

  it('keeps text->tool->text->tool->text chronological inside one card with trailing text outside', async () => {
    const wrapper = mount(HarnessMessageView, {
      props: {
        message: makeAssistant([
          makePart({ id: 't1', type: 'text', output: 'First thought' }),
          makePart({ id: 'tool-1', type: 'tool', tool: 'read', title: 'Read a.ts' }),
          makePart({ id: 't2', type: 'text', output: 'Middle note' }),
          makePart({ id: 'tool-2', type: 'tool', tool: 'grep', title: 'Grep foo' }),
          makePart({ id: 't3', type: 'text', output: 'Final answer' }),
        ]),
      },
    })

    // Streaming stays flat (no card yet); the finished view wraps once.
    expect(
      wrapper.findAll('[data-block-kind]').map((node) => node.attributes('data-block-kind')),
    ).toEqual(['workedFor', 'text'])
    await expandWorkedFor(wrapper)
    const inner = wrapper
      .get('[data-block-kind="workedFor"]')
      .findAll('[data-block-kind]')
      .map((node) => node.attributes('data-block-kind'))
    expect(inner).toEqual(['text', 'single', 'text', 'single'])
    const text = wrapper.text()
    expect(text.indexOf('First thought')).toBeLessThan(text.indexOf('Read a.ts'))
    expect(text.indexOf('Read a.ts')).toBeLessThan(text.indexOf('Middle note'))
    expect(text.indexOf('Middle note')).toBeLessThan(text.indexOf('Grep foo'))
    expect(text.indexOf('Grep foo')).toBeLessThan(text.indexOf('Final answer'))
  })

  it('keeps a delivered steer visible between two Worked for cards in chronological order', () => {
    const wrapper = mount(HarnessMessageView, {
      props: {
        message: makeAssistant([
          makePart({ id: 't1', type: 'text', output: 'Looking around' }),
          makePart({ id: 'tool-1', type: 'tool', tool: 'read', title: 'Read index.ts' }),
          makePart({
            id: 'steer-1',
            type: 'steer',
            output: 'Use pnpm instead',
            meta: { steer_id: 's1' },
          }),
          makePart({ id: 't2', type: 'text', output: 'Switching now' }),
          makePart({ id: 'tool-2', type: 'tool', tool: 'bash', title: 'Run pnpm install' }),
          makePart({ id: 't3', type: 'text', output: 'All done' }),
        ]),
      },
    })

    const kinds = wrapper
      .findAll('[data-block-kind]')
      .map((node) => node.attributes('data-block-kind'))
      .filter((kind) => ['workedFor', 'steer', 'text'].includes(kind ?? ''))
    expect(kinds.slice(0, 3)).toEqual(['workedFor', 'steer', 'workedFor'])
    // The steer is a top-level row, not nested in a collapsed card.
    const steer = wrapper.get('[data-block-kind="steer"]')
    expect(steer.element.closest('[data-block-kind="workedFor"]')).toBeNull()
    expect(steer.text()).toContain('Use pnpm instead')
    expect(wrapper.findAll('[data-testid="harness-worked-for"]')).toHaveLength(2)
    // The footer copies only the closing answer, never the user's steer.
    expect(wrapper.findComponent(HarnessMessageFooter).props('copyText')).toBe('All done')
  })
})

describe('HarnessMessageView live store updates', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    resetProviderCatalogCache()
  })

  /** Mount a live turn on a reactive store array, counting component updates. */
  function mountLiveTurn(parts: HarnessPart[]) {
    const updates = new Map<string, number>()
    const messages = reactive([makeAssistant(parts, { completed_at: null })]) as HarnessMessage[]
    const wrapper = mount(HarnessMessageView, {
      props: { message: nth(messages, 0), streaming: true, models: [] },
      global: {
        mixins: [
          {
            updated() {
              const name = getCurrentInstance()?.type.__name
              if (name) updates.set(name, (updates.get(name) ?? 0) + 1)
            },
          },
        ],
      },
    })
    const apply = async (delta: HarnessPartDelta, partId: string) => {
      applyPartDelta(messages, 'session-1', delta, { messageId: 'msg-1', partId })
      await nextTick()
    }
    return { wrapper, updates, apply }
  }

  function workTurn(): HarnessPart[] {
    const parts: HarnessPart[] = []
    for (let step = 0; step < 3; step += 1) {
      parts.push(makePart({ id: `intro-${String(step)}`, output: `Step ${String(step)}` }))
      parts.push(
        makePart({ id: `read-${String(step)}`, type: 'tool', tool: 'read', title: 'Read a' }),
      )
      parts.push(
        makePart({ id: `grep-${String(step)}`, type: 'tool', tool: 'grep', title: 'Grep b' }),
      )
    }
    parts.push(makePart({ id: 'live', state: 'running', output: 'Answer' }))
    return parts
  }

  it('re-renders only the streaming text block for each streamed token', async () => {
    const { wrapper, updates, apply } = mountLiveTurn(workTurn())

    for (let token = 0; token < 5; token += 1) await apply({ text: ' more' }, 'live')

    expect(wrapper.get('[data-part-id="live"]').text()).toBe('Answer more more more more more')
    expect(Object.fromEntries(updates)).toEqual({ HarnessBlockList: 5 })
  })
})
