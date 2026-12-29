import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { mount } from '@vue/test-utils'

import HarnessQuestionSheet from './HarnessQuestionSheet.vue'
import type { HarnessQuestionRequest } from '@opencuria/chat-core/harness'
import { useAuthStore } from '@/stores/auth'
import { loadQuestionInputCache, questionInputCacheKey } from '@/lib/questionInputCache'
import { nth, present } from '@/components/queries.fixtures'

beforeEach(() => {
  setActivePinia(createPinia())
  const auth = useAuthStore()
  auth.user = {
    id: 1,
    email: 'test@example.test',
    first_name: '',
    last_name: '',
    is_instance_admin: false,
    has_password: true,
  }
  auth.activeOrganizationId = 'org-1'
})
afterEach(() => vi.restoreAllMocks())

function makeRequest(overrides: Partial<HarnessQuestionRequest> = {}): HarnessQuestionRequest {
  return {
    request_id: 'q-1',
    session_id: 'session-1',
    workspace_id: 'ws-1',
    questions: [
      {
        header: 'Setup',
        question: 'Which tool?',
        options: [
          { label: 'Option A', description: 'first' },
          { label: 'Option B', description: 'second' },
        ],
      },
      { question: 'Free text?' },
    ],
    ...overrides,
  }
}

describe('HarnessQuestionSheet', () => {
  it('selects an option via keyboard letter and continues', async () => {
    const wrapper = mount(HarnessQuestionSheet, { props: { requests: [makeRequest()] } })

    await wrapper.find('[data-testid="composer-question-sheet"]').trigger('keydown', { key: 'b' })
    const options = wrapper.findAll('[data-testid="composer-question-option"]')
    expect(nth(options, 1).attributes('data-variant')).toBe('default')

    await wrapper.find('[data-testid="composer-question-submit"]').trigger('click')
    expect(wrapper.emitted('submit')).toEqual([['q-1', ['Option B', '']]])
  })

  it('skips via Escape and pages between requests', async () => {
    const wrapper = mount(HarnessQuestionSheet, {
      props: { requests: [makeRequest(), makeRequest({ request_id: 'q-2' })] },
    })

    await wrapper.find('[data-testid="composer-question-next"]').trigger('click')
    expect(wrapper.find('[data-testid="composer-question-pager"]').text()).toContain('2 of 2')

    await wrapper
      .find('[data-testid="composer-question-sheet"]')
      .trigger('keydown', { key: 'Escape' })
    expect(wrapper.emitted('skip')).toEqual([['q-2']])
  })

  it('submits custom text instead of a selected option', async () => {
    const wrapper = mount(HarnessQuestionSheet, { props: { requests: [makeRequest()] } })

    await nth(wrapper.findAll('[data-testid="composer-question-option"]'), 0).trigger('click')
    await nth(wrapper.findAll('[data-testid="composer-question-custom"]'), 0).setValue('neither')
    await wrapper.find('[data-testid="composer-question-submit"]').trigger('click')
    expect(wrapper.emitted('submit')).toEqual([['q-1', ['neither', '']]])
  })

  it('appends custom text to multi-select answers', async () => {
    const wrapper = mount(HarnessQuestionSheet, {
      props: {
        requests: [
          makeRequest({
            questions: [
              {
                question: 'Pick some',
                multiple: true,
                options: [
                  { label: 'Option A', description: 'first' },
                  { label: 'Option B', description: 'second' },
                ],
              },
            ],
          }),
        ],
      },
    })

    const options = wrapper.findAll('[data-testid="composer-question-option"]')
    await nth(options, 0).trigger('click')
    await nth(options, 1).trigger('click')
    await wrapper.get('[data-testid="composer-question-custom"]').setValue('extra')
    await wrapper.find('[data-testid="composer-question-submit"]').trigger('click')
    expect(wrapper.emitted('submit')).toEqual([
      ['q-1', [`Option A${String.fromCharCode(0)}Option B${String.fromCharCode(0)}extra`]],
    ])
  })
})

describe('question draft restoration', () => {
  it('saves every edit immediately and restores after unmount without submitting', async () => {
    const request = makeRequest()
    const key = questionInputCacheKey({ userId: 1, organizationId: 'org-1' }, request)
    const wrapper = mount(HarnessQuestionSheet, { props: { requests: [request] } })
    await nth(wrapper.findAll('[data-testid="composer-question-option"]'), 1).trigger('click')
    const input = nth(wrapper.findAll('[data-testid="composer-question-custom"]'), 1)
    ;(input.element as HTMLInputElement).value = '  unfinished answer  '
    const edit = input.trigger('input')
    // No nextTick/unmount hook is required for the last keystroke to be safe.
    expect(loadQuestionInputCache(key, 2)).toEqual({
      answers: ['Option B', ''],
      custom: ['', '  unfinished answer  '],
    })
    await edit
    expect(wrapper.emitted('submit')).toBeUndefined()
    wrapper.unmount()

    const restored = mount(HarnessQuestionSheet, { props: { requests: [request] } })
    expect(
      nth(restored.findAll('[data-testid="composer-question-option"]'), 1).attributes(
        'aria-checked',
      ),
    ).toBe('true')
    expect(
      (
        nth(restored.findAll('[data-testid="composer-question-custom"]'), 1)
          .element as HTMLInputElement
      ).value,
    ).toBe('  unfinished answer  ')
    await restored.get('[data-testid="composer-question-submit"]').trigger('click')
    expect(restored.emitted('submit')).toEqual([['q-1', ['Option B', 'unfinished answer']]])
    // Emitting alone is not a successful submission; only the store clears it.
    expect(loadQuestionInputCache(key, 2)).not.toBeNull()
    restored.unmount()
  })

  it('isolates a reused request id across chat, workspace, user and organization changes', async () => {
    const request = makeRequest()
    const wrapper = mount(HarnessQuestionSheet, { props: { requests: [request] } })
    await nth(wrapper.findAll('[data-testid="composer-question-custom"]'), 1).setValue('original')
    for (const changed of [
      makeRequest({ session_id: 'other-session' }),
      makeRequest({ workspace_id: 'other-workspace' }),
    ]) {
      await wrapper.setProps({ requests: [changed] })
      expect(
        (
          nth(wrapper.findAll('[data-testid="composer-question-custom"]'), 1)
            .element as HTMLInputElement
        ).value,
      ).toBe('')
    }
    await wrapper.setProps({ requests: [request] })
    const auth = useAuthStore()
    auth.activeOrganizationId = 'org-2'
    await wrapper.vm.$nextTick()
    expect(
      (
        nth(wrapper.findAll('[data-testid="composer-question-custom"]'), 1)
          .element as HTMLInputElement
      ).value,
    ).toBe('')
    auth.activeOrganizationId = 'org-1'
    auth.user = { ...present(auth.user), id: 2 }
    await wrapper.vm.$nextTick()
    expect(
      (
        nth(wrapper.findAll('[data-testid="composer-question-custom"]'), 1)
          .element as HTMLInputElement
      ).value,
    ).toBe('')
    auth.user = { ...auth.user, id: 1 }
    await wrapper.vm.$nextTick()
    expect(
      (
        nth(wrapper.findAll('[data-testid="composer-question-custom"]'), 1)
          .element as HTMLInputElement
      ).value,
    ).toBe('original')
    wrapper.unmount()
  })

  it('keeps editing usable when storage writes fail', async () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('quota')
    })
    const wrapper = mount(HarnessQuestionSheet, { props: { requests: [makeRequest()] } })
    await nth(wrapper.findAll('[data-testid="composer-question-custom"]'), 0).setValue('manual')
    await wrapper.get('[data-testid="composer-question-submit"]').trigger('click')
    expect(wrapper.emitted('submit')).toEqual([['q-1', ['manual', '']]])
    wrapper.unmount()
  })
})
