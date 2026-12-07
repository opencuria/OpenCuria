import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import type { ScheduledTask } from '@opencuria/chat-core/scheduledTasks'
import { buildScheduledTask } from '@opencuria/chat-core/scheduledTasks.fixtures'

import type { CalendarBlock } from '@/lib/scheduleCalendar'
import ScheduleBlockDetails from './ScheduleBlockDetails.vue'
import { calendarBlock, occurrence } from './calendarBlocks.fixtures'

interface DetailOptions {
  task?: Partial<ScheduledTask>
  movable?: boolean
  busy?: boolean
  zone?: string
}

function mountDetails(block: CalendarBlock, options: DetailOptions = {}) {
  return mount(ScheduleBlockDetails, {
    props: {
      block,
      task: buildScheduledTask({ name: 'Triage', ...options.task }),
      workspaceName: 'Alpha',
      color: 'rgb(1, 2, 3)',
      movable: options.movable ?? false,
      busy: options.busy ?? false,
      zone: options.zone ?? 'UTC',
    },
  })
}

function testId(wrapper: ReturnType<typeof mountDetails>, id: string) {
  return wrapper.find(`[data-testid="schedule-${id}"]`)
}

const PLANNED = calendarBlock([occurrence('2026-12-07T09:00:00Z')])

describe('ScheduleBlockDetails', () => {
  it('describes a planned run, offers pause, edit and run now, and says how to move it', async () => {
    const wrapper = mountDetails(PLANNED, { movable: true })
    expect(wrapper.text()).toContain('Triage')
    expect(wrapper.text()).toContain('Alpha · ')
    expect(wrapper.text()).toContain('Drag in the calendar to change the time.')
    expect(testId(wrapper, 'open-chat').exists()).toBe(false)
    expect(testId(wrapper, 'toggle-task').text()).toBe('Pause')
    for (const id of ['edit-task', 'run-now', 'toggle-task'])
      await testId(wrapper, id).trigger('click')
    expect(Object.keys(wrapper.emitted())).toEqual(
      expect.arrayContaining(['edit', 'run', 'toggle']),
    )
  })

  it('notes a paused task and offers to resume it, but not once it ended', () => {
    const paused = mountDetails(PLANNED, { task: { enabled: false }, movable: true })
    expect(paused.text()).toContain('Paused · this run will not start.')
    expect(paused.text()).not.toContain('Drag in the calendar')
    expect(testId(paused, 'toggle-task').text()).toBe('Resume')
    const ended = mountDetails(PLANNED, {
      task: { recurrence: 'once', run_date: '2025-01-01', enabled: false },
    })
    expect(testId(ended, 'toggle-task').exists()).toBe(false)
  })

  it('shows the status and error of a past run and opens its chat', async () => {
    const block = calendarBlock([
      occurrence('2026-12-07T09:00:00Z', 'error', {
        session_id: 'session-9',
        error: 'Runner gone',
        assistant_error: 'Model refused',
      }),
    ])
    const wrapper = mountDetails(block, { busy: true })
    const status = wrapper.get('[data-testid="schedule-block-status"]')
    expect(status.text()).toBe('Failed')
    expect(status.get('span').classes()).toContain('text-destructive')
    expect(wrapper.text()).toContain('Model refused')
    expect(testId(wrapper, 'toggle-task').exists()).toBe(false)
    expect(testId(wrapper, 'run-now').attributes('disabled')).toBeDefined()
    await testId(wrapper, 'open-chat').trigger('click')
    expect(wrapper.emitted('openChat')).toEqual([[block.occurrences[0]?.run]])
  })

  it('counts the runs of a series by status', () => {
    const block = calendarBlock([
      occurrence('2026-12-07T09:00:00Z', 'succeeded'),
      occurrence('2026-12-07T09:30:00Z', 'succeeded'),
      occurrence('2026-12-07T10:00:00Z', 'error', { session_id: 's', error: 'boom' }),
    ])
    const wrapper = mountDetails(block)
    expect(wrapper.text()).toContain('Runs')
    expect(wrapper.get('[data-testid="schedule-block-status"]').text()).toBe('2 succeeded1 failed')
    expect(wrapper.text()).toContain('Every 30 min')
    expect(testId(wrapper, 'open-chat').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('boom')
  })

  it('names the task time when the calendar shows another zone', () => {
    const wrapper = mountDetails(PLANNED, {
      task: { timezone_name: 'Europe/Berlin' },
      zone: 'UTC',
    })
    expect(wrapper.text()).toContain('Task time')
    expect(wrapper.text()).toContain('10:00 Europe/Berlin')
    expect(mountDetails(PLANNED).text()).not.toContain('Task time')
  })
})
