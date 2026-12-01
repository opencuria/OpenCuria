import { describe, expect, it, vi } from 'vitest'
import { requestHarnessPartDetailKey } from '@/lib/harnessPartDetail'
import { mount } from '@vue/test-utils'

import HarnessQuestionCard from './HarnessQuestionCard.vue'
import type { HarnessPart } from '@opencuria/chat-core/harness'

function makePart(overrides: Partial<HarnessPart> = {}): HarnessPart {
  return {
    id: 'q-1',
    session_id: 'session-1',
    type: 'tool',
    state: 'completed',
    tool: 'question',
    title: 'Which mode?',
    output: '',
    ...overrides,
  }
}

function answeredPart(): HarnessPart {
  return makePart({
    output: '{"answers":["Build"]}',
    input: {
      arguments: JSON.stringify({ questions: [{ question: 'Which mode?' }] }),
    },
  })
}

describe('HarnessQuestionCard', () => {
  it('pairs the question with its answer', () => {
    const wrapper = mount(HarnessQuestionCard, { props: { part: answeredPart() } })

    expect(wrapper.get('[data-testid="harness-question-card"]').text()).toContain('Which mode?')
    expect(wrapper.get('[data-testid="harness-question-card-answer"]').text()).toBe('Build')
    expect(wrapper.find('[data-testid="harness-question-card-status"]').exists()).toBe(false)
  })

  it('marks a rejected question as skipped', () => {
    const wrapper = mount(HarnessQuestionCard, {
      props: {
        part: makePart({
          state: 'error',
          output: "Tool 'question' failed: Question rejected by user",
          input: {
            arguments: JSON.stringify({ questions: [{ question: 'Which mode?' }] }),
          },
        }),
      },
    })

    expect(wrapper.get('[data-testid="harness-question-card-status"]').text()).toBe('Skipped')
    expect(wrapper.text()).toContain('Which mode?')
  })

  it('renders bounded live question rows and generic error status without opening detail', () => {
    const request = vi.fn().mockResolvedValue(true)
    const wrapper = mount(HarnessQuestionCard, {
      props: {
        part: makePart({
          state: 'error',
          output: 'Tool failed',
          detail_loaded: false,
          display: { tool: 'question', question_rows: [{ question: 'Continue?', answer: '' }] },
          input: { tool: 'question' },
        }),
      },
      global: { provide: { [requestHarnessPartDetailKey as symbol]: request } },
    })
    expect(wrapper.text()).toContain('Continue?')
    expect(wrapper.get('[data-testid="harness-question-card-status"]').text()).toBe('Failed')
    expect(request).not.toHaveBeenCalled()
  })

  it('marks a timed-out question as timed out', () => {
    const wrapper = mount(HarnessQuestionCard, {
      props: {
        part: makePart({
          state: 'error',
          output: "Tool 'question' failed: Question timed out after 30s",
          input: {
            arguments: JSON.stringify({ questions: [{ question: 'Which mode?' }] }),
          },
        }),
      },
    })

    expect(wrapper.get('[data-testid="harness-question-card-status"]').text()).toBe('Timed out')
  })
})
