import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { buildScheduledTask } from '@opencuria/chat-core/scheduledTasks.fixtures'

import ScheduleTaskRail from './ScheduleTaskRail.vue'

const TASKS = [
  buildScheduledTask({ id: 'b', name: 'Beta report', workspace_id: 'ws-2' }),
  buildScheduledTask({ id: 'a', name: 'Alpha check', workspace_id: 'ws-2', enabled: false }),
  buildScheduledTask({ id: 'c', name: 'Cleanup', workspace_id: 'ws-1' }),
  buildScheduledTask({ id: 'x', name: 'Orphan', workspace_id: 'gone' }),
  buildScheduledTask({
    id: 'done',
    name: 'Once',
    workspace_id: 'ws-1',
    recurrence: 'once',
    run_date: '2025-01-01',
    enabled: false,
  }),
]

function mountRail(busy: string[] = [], focusTaskId: string | null = null) {
  return mount(ScheduleTaskRail, {
    props: {
      tasks: TASKS,
      workspaceNames: new Map([
        ['ws-1', 'Zulu'],
        ['ws-2', 'Alpha'],
      ]),
      colors: new Map([['ws-1', 'red']]),
      focusTaskId,
      busyTaskIds: new Set(busy),
    },
  })
}

describe('ScheduleTaskRail', () => {
  it('groups tasks by workspace, both sorted by name', () => {
    const wrapper = mountRail()
    expect(wrapper.findAll('h3').map((heading) => heading.text())).toEqual([
      'Alpha',
      'Unknown workspace',
      'Zulu',
    ])
    expect(
      wrapper
        .findAll('[data-testid^="schedule-rail-task-"]')
        .map((row) => row.attributes('data-testid')),
    ).toEqual([
      'schedule-rail-task-a',
      'schedule-rail-task-b',
      'schedule-rail-task-x',
      'schedule-rail-task-c',
      'schedule-rail-task-done',
    ])
    expect(wrapper.get('[data-testid="schedule-rail-task-a"]').text()).toContain('Paused · ')
  })

  it('highlights, opens and pauses tasks', async () => {
    const wrapper = mountRail([], 'b')
    expect(wrapper.get('[data-testid="schedule-rail-task-b"]').classes()).toContain('bg-muted')
    await wrapper.get('[data-testid="schedule-rail-task-c"]').trigger('mouseenter')
    await wrapper.get('[aria-label="Open scheduled task Cleanup"]').trigger('click')
    await wrapper.get('[data-testid="schedule-rail-toggle-c"]').trigger('click')
    await wrapper.get('[data-testid="schedule-task-rail"]').trigger('mouseleave')
    expect(wrapper.emitted('focus')).toEqual([['c'], [null]])
    expect(wrapper.emitted('open')).toEqual([['c']])
    expect(wrapper.emitted('toggle')).toEqual([[TASKS[2], false]])
    expect(wrapper.get('[data-testid="schedule-rail-toggle-a"]').attributes('aria-label')).toBe(
      'Resume Alpha check',
    )
  })

  it('locks the switch of busy and ended tasks', () => {
    const wrapper = mountRail(['b'])
    expect(
      wrapper.get('[data-testid="schedule-rail-toggle-b"]').attributes('disabled'),
    ).toBeDefined()
    expect(
      wrapper.get('[data-testid="schedule-rail-toggle-done"]').attributes('disabled'),
    ).toBeDefined()
    expect(
      wrapper.get('[data-testid="schedule-rail-toggle-c"]').attributes('disabled'),
    ).toBeUndefined()
  })
})
