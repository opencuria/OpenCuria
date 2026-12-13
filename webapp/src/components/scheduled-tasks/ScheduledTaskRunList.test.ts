import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import type { ScheduledTaskRun } from '@opencuria/chat-core/scheduledTasks'
import { buildScheduledTaskRun } from '@opencuria/chat-core/scheduledTasks.fixtures'

import ScheduledTaskRunList from './ScheduledTaskRunList.vue'

function mountList(runs: ScheduledTaskRun[], state: { loading?: boolean; error?: string } = {}) {
  return mount(ScheduledTaskRunList, {
    props: { runs, loading: state.loading ?? false, error: state.error ?? '' },
  })
}

describe('ScheduledTaskRunList', () => {
  it('lists runs with status, time, error and reason and opens their chat', async () => {
    const failed = buildScheduledTaskRun({
      id: 'r1',
      status: 'error',
      session_id: 's1',
      started_at: '2026-12-07T09:00:00Z',
      error: 'Runner offline',
      assistant_error: 'Model refused',
    })
    const skipped = buildScheduledTaskRun({
      id: 'r2',
      status: 'skipped',
      reason: 'workspace_busy',
      scheduled_for: 'not a date',
    })
    const wrapper = mountList([failed, skipped])
    const [first, second] = wrapper.findAll('[data-testid="run-history"] > div')
    expect(first?.text()).toContain('Failed')
    expect(first?.text()).toContain('Model refused')
    expect(first?.find('.bg-destructive').exists()).toBe(true)
    expect(second?.text()).toContain('workspace busy')
    expect(second?.text()).toContain('—')
    expect(second?.find('button').exists()).toBe(false)
    await wrapper.get('[data-testid="open-run-r1"]').trigger('click')
    expect(wrapper.emitted('open')).toEqual([[failed]])
  })

  it('shows loading, an error with retry, and the empty state', async () => {
    expect(mountList([], { loading: true }).text()).toContain('Loading runs…')
    const failed = mountList([], { error: 'Could not load runs' })
    expect(failed.get('[data-testid="task-runs-error"]').text()).toContain('Could not load runs')
    await failed.get('button').trigger('click')
    expect(failed.emitted('retry')).toHaveLength(1)
    expect(mountList([]).text()).toContain('No runs yet.')
  })
})
