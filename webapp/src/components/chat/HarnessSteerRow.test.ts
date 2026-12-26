import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { ref } from 'vue'

import HarnessSteerRow from './HarnessSteerRow.vue'
import { harnessWorkspaceIdKey } from '@/lib/harnessWorkspaceContext'
import type { HarnessPart } from '@opencuria/chat-core/harness'

vi.mock('@/services/workspaceFiles', () => import('@/services/workspaceFiles.fixtures'))

function makeSteerPart(output: string, skillIds?: string[]): HarnessPart {
  return {
    id: 'steer-part-1',
    session_id: 'session-1',
    type: 'steer',
    state: 'completed',
    title: '',
    output,
    meta: { steer_id: 'steer-1', ...(skillIds ? { skill_ids: skillIds } : {}) },
  }
}

function mountRow(part: HarnessPart) {
  setActivePinia(createPinia())
  return mount(HarnessSteerRow, {
    props: { part },
    global: { provide: { [harnessWorkspaceIdKey as symbol]: ref('ws-1') } },
  })
}

describe('HarnessSteerRow', () => {
  it('offers no edit, fork or copy actions', () => {
    const wrapper = mountRow(makeSteerPart('hello'))
    expect(wrapper.find('button').exists()).toBe(false)
    expect(wrapper.find('[data-testid="message-edit"]').exists()).toBe(false)
  })

  it('names the skills it was sent with, and none without', () => {
    const wrapper = mountRow(makeSteerPart('hello', ['0f1e2d3c-skill']))
    // The list of skills is not loaded here, so the pill keeps the short id.
    expect(wrapper.get('[data-testid="message-skill-pill"]').text()).toBe('0f1e2d3c')
    expect(mountRow(makeSteerPart('hello')).find('[data-testid="message-skills"]').exists()).toBe(
      false,
    )
  })

  it('renders mention badges and image thumbnails like a user message', async () => {
    const wrapper = mountRow(
      makeSteerPart('Fix @file:/workspace/src/a.ts see @file:/workspace/cat.png'),
    )
    await new Promise((resolve) => setTimeout(resolve, 60))

    expect(wrapper.findAll('[data-testid="mention-badge-file"]').length).toBeGreaterThanOrEqual(1)
    expect(wrapper.find('[data-testid="mention-images"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="mention-images"]').classes()).toContain('justify-end')
  })
})
