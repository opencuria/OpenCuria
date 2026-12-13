import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'

import HarnessSheetStack from './HarnessSheetStack.vue'
import type { ComposerSheet } from '@opencuria/chat-core/composerSheets'
import type { HarnessTodo } from '@opencuria/chat-core/harness'
import { nth } from '@/components/queries.fixtures'

vi.mock('@/components/chat/HarnessMentionSheet.vue', () => ({
  default: {
    props: ['candidates', 'activeIndex'],
    template: '<div data-testid="mention-stub">{{ candidates.length }}:{{ activeIndex }}</div>',
  },
}))

vi.mock('@/components/chat/HarnessQuestionSheet.vue', () => ({
  default: {
    props: ['requests', 'submitting'],
    template: '<div data-testid="question-stub">{{ requests.length }}</div>',
  },
}))

vi.mock('@/components/chat/HarnessPermissionSheet.vue', () => ({
  default: {
    props: ['requests', 'resolving'],
    template:
      '<div data-testid="permission-stub">{{ requests.length }}:{{ requests[0]?.tool }}</div>',
  },
}))

vi.mock('@/components/chat/HarnessContextSheet.vue', () => ({
  default: {
    props: ['context'],
    template:
      '<div data-testid="context-stub">{{ context.percent }}:{{ context.used }}/{{ context.limit }}</div>',
  },
}))

vi.mock('@/components/chat/HarnessTodoSheet.vue', () => ({
  default: {
    name: 'HarnessTodoSheet',
    props: ['todos', 'open'],
    template: '<div data-testid="todo-stub">{{ todos.length }}</div>',
  },
}))

vi.mock('@/components/chat/HarnessNoticeSheet.vue', () => ({
  default: {
    props: ['notice'],
    template: '<div data-testid="notice-stub">{{ notice.text }}:{{ notice.tone }}</div>',
  },
}))

vi.mock('@/components/chat/HarnessQueueSheet.vue', () => ({
  default: {
    name: 'HarnessQueueSheet',
    props: ['steers', 'scheduled'],
    emits: ['withdraw', 'send-scheduled', 'withdraw-scheduled', 'reschedule-scheduled'],
    template:
      '<button data-testid="queue-stub" @click="$emit(\'withdraw\', steers[0].id)">{{ steers.length }}:{{ scheduled.length }}</button>',
  },
}))

vi.mock('@/components/chat/HarnessProcessSheet.vue', () => ({
  default: {
    template: '<div data-testid="process-stub" />',
  },
}))

function makeTodo(id: string, overrides: Partial<HarnessTodo> = {}): HarnessTodo {
  return { id, content: id, status: 'pending', priority: 'medium', order: 0, ...overrides }
}

function makeSheets(): ComposerSheet[] {
  return [
    {
      kind: 'mention',
      mention: {
        candidates: [{ kind: 'file', label: 'a.ts', insert: 'file:a.ts' }],
        activeIndex: 0,
      },
    },
    {
      kind: 'question',
      question: {
        request_id: 'q-1',
        session_id: 's-1',
        workspace_id: 'ws-1',
        questions: [{ question: 'Which?' }],
      },
      questions: [
        {
          request_id: 'q-1',
          session_id: 's-1',
          workspace_id: 'ws-1',
          questions: [{ question: 'Which?' }],
        },
      ],
    },
    {
      kind: 'permission',
      permission: {
        request_id: 'p-1',
        session_id: 's-1',
        workspace_id: 'ws-1',
        tool: 'bash',
        pattern: 'ls',
        title: 'Run ls',
      },
      permissions: [
        {
          request_id: 'p-1',
          session_id: 's-1',
          workspace_id: 'ws-1',
          tool: 'bash',
          pattern: 'ls',
          title: 'Run ls',
        },
      ],
    },
    { kind: 'todos', todos: [makeTodo('t1')] },
  ]
}

describe('HarnessSheetStack', () => {
  it('renders the topmost sheet interactively and lower sheets as peek edges', () => {
    const wrapper = mount(HarnessSheetStack, { props: { sheets: makeSheets() } })

    expect(wrapper.find('[data-testid="composer-sheet-top"]').attributes('data-sheet-kind')).toBe(
      'mention',
    )
    expect(wrapper.find('[data-testid="mention-stub"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="question-stub"]').exists()).toBe(false)

    const peeks = wrapper.findAll('[data-testid="composer-sheet-peek"]')
    expect(peeks).toHaveLength(3)
    for (const peek of peeks) {
      expect(peek.attributes('aria-hidden')).toBe('true')
      expect(peek.classes()).toContain('pointer-events-none')
    }
  })

  it('forwards question submit/skip and permission resolve events', () => {
    const wrapper = mount(HarnessSheetStack, {
      props: {
        sheets: [nth(makeSheets(), 1), nth(makeSheets(), 2)],
      },
    })
    const questions = wrapper.findAllComponents({ name: 'HarnessQuestionSheet' })
    expect(questions).toHaveLength(1)
    const question = nth(questions, 0)
    question.vm.$emit('submit', 'q-1', ['a'])
    question.vm.$emit('skip', 'q-1')

    expect(wrapper.emitted('question-submit')).toEqual([['q-1', ['a']]])
    expect(wrapper.emitted('question-skip')).toEqual([['q-1']])
  })
})
