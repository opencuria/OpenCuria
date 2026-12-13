import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

import HarnessSubtaskCard from './HarnessSubtaskCard.vue'
import { useHarnessStore } from '@/stores/harness'
import type { HarnessPart } from '@opencuria/chat-core/harness'

vi.mock('./HarnessDesktopMini.vue', () => ({
  default: { template: '<div data-testid="harness-desktop-mini" />' },
}))

vi.mock('@/services/harness.api', async () => {
  const actual =
    await vi.importActual<typeof import('@/services/harness.api')>('@/services/harness.api')
  return {
    ...actual,
    listEngineModels: vi.fn().mockResolvedValue([]),
  }
})

function makeSubtaskPart(overrides: Partial<HarnessPart> = {}): HarnessPart {
  return {
    id: 'part-sub-1',
    message_id: 'msg-1',
    session_id: 'session-parent',
    type: 'subtask',
    state: 'completed',
    title: 'Find desktop VNC renderer',
    output: 'found it',
    meta: { subtask_id: 'sub-1', agent: 'explore', child_session_id: 'session-child' },
    ...overrides,
  }
}

describe('HarnessSubtaskCard', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('renders a completed timeline row with type and Completed', () => {
    const wrapper = mount(HarnessSubtaskCard, {
      props: { part: makeSubtaskPart() },
    })

    expect(wrapper.get('[data-testid="harness-subtask-row"]').text()).toContain(
      'Find desktop VNC renderer',
    )
    expect(wrapper.get('[data-testid="harness-subtask-type"]').text()).toBe('Explorer')
    expect(wrapper.get('[data-testid="harness-subtask-activity"]').text()).toBe('Completed')
    expect(
      wrapper.get('[data-testid="harness-subtask-indicator"]').attributes('data-running'),
    ).toBe('0')
    expect(wrapper.find('[data-testid="harness-subtask-indicator"] svg').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('explore')
  })

  it('shows the running child tool title as activity', () => {
    const store = useHarnessStore()
    store.messagesBySession['session-child'] = [
      {
        id: 'child-msg',
        session_id: 'session-child',
        role: 'assistant',
        content: '',
        parts: [
          {
            id: 'child-tool',
            session_id: 'session-child',
            type: 'tool',
            state: 'running',
            tool: 'read',
            title: 'Read renderer.ts',
            output: '',
          },
        ],
      },
    ]

    const wrapper = mount(HarnessSubtaskCard, {
      props: {
        part: makeSubtaskPart({ state: 'running', output: '' }),
      },
    })

    expect(wrapper.get('[data-testid="harness-subtask-activity"]').text()).toBe('Read renderer.ts')
  })

  it('opens the child chat linked by the backend', async () => {
    const wrapper = mount(HarnessSubtaskCard, {
      props: { part: makeSubtaskPart() },
    })
    await wrapper.get('[data-testid="harness-subtask-row"]').trigger('click')

    expect(wrapper.emitted('openSubtask')).toEqual([['session-child']])
  })

  it('leaves an unlinked subtask disabled even when a matching child exists', async () => {
    useHarnessStore().sessions = [
      {
        summary: '',
        reasoning_effort: '',
        skill_ids: [],
        unread: false,
        manual_unread: false,
        needs_attention: false,
        attention_kind: '',
        created_at: '2026-01-01T00:00:00Z',
        updated_at: '2026-01-01T00:00:00Z',
        id: 'session-child',
        workspace_id: 'workspace-1',
        harness_id: 'native',
        parent_id: 'session-parent',
        title: 'Find desktop VNC renderer',
        mode: 'build',
        agent_name: 'explore',
        model: 'm',
        status: 'idle',
        cost: 0,
        tokens: {},
      },
    ]
    const wrapper = mount(HarnessSubtaskCard, {
      props: { part: makeSubtaskPart({ meta: { subtask_id: 'sub-1', agent: 'explore' } }) },
    })

    expect(wrapper.get('button').element.disabled).toBe(true)
    await wrapper.get('button').trigger('click')
    expect(wrapper.emitted('openSubtask')).toBeUndefined()
  })

  it('shows Failed when the subtask errored', () => {
    const wrapper = mount(HarnessSubtaskCard, {
      props: { part: makeSubtaskPart({ state: 'error', output: 'boom' }) },
    })

    expect(wrapper.get('[data-testid="harness-subtask-activity"]').text()).toBe('Failed')
  })
})
