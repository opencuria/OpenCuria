import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { defaultScheduleDraft, type ScheduleDraft } from '@opencuria/chat-core/scheduleDrafts'

import { selectStubs } from '@/components/ui/stubs.fixtures'
import ScheduledTaskSchedule from './ScheduledTaskSchedule.vue'

/** Monday, 7 Dec 2026, 08:00 UTC. */
const NOW = new Date('2026-12-07T08:00:00Z')

interface Options {
  timezone?: string
  enabled?: boolean
  errors?: Record<string, string>
}

function mountSchedule(schedule: Partial<ScheduleDraft>, options: Options = {}) {
  return mount(ScheduledTaskSchedule, {
    props: {
      schedule: { ...defaultScheduleDraft('UTC'), ...schedule },
      timezone: options.timezone ?? 'UTC',
      enabled: options.enabled ?? true,
      errors: options.errors ?? {},
      busy: false,
      nextRunAt: null,
    },
    global: { stubs: selectStubs },
  })
}

function testId(wrapper: ReturnType<typeof mountSchedule>, id: string) {
  return wrapper.get(`[data-testid="${id}"]`)
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.setSystemTime(NOW)
})

afterEach(() => {
  vi.useRealTimers()
})

describe('ScheduledTaskSchedule', () => {
  it('switches the repeat mode and keeps the draft consistent', async () => {
    const wrapper = mountSchedule({ mode: 'once', date: '2026-12-07', times: ['09:00'] })
    expect(testId(wrapper, 'schedule-mode-once').attributes('aria-checked')).toBe('true')
    await testId(wrapper, 'schedule-mode-cron').trigger('click')
    const updates = wrapper.emitted<[string, unknown]>('update') ?? []
    expect(updates.map(([key]) => key)).toEqual(['cron_expression', 'date', 'mode'])
    expect(updates[2]).toEqual(['mode', 'cron'])
    expect(updates[0]?.[1]).toBe('0 9 7 12 *')
  })

  it('previews a one-time run and flags one in the past', () => {
    const upcoming = mountSchedule({ mode: 'once', date: '2026-12-07', times: ['09:00'] })
    expect(testId(upcoming, 'schedule-summary').text()).toMatch(/Next run · .*9:00.* in UTC/)
    expect(upcoming.find('[data-testid="task-date-error"]').exists()).toBe(false)
    const past = mountSchedule({ mode: 'once', date: '2026-12-07', times: ['07:00'] })
    expect(testId(past, 'task-date-error').text()).not.toBe('')
    const ended = mountSchedule(
      { mode: 'once', date: '2026-12-07', times: ['07:00'] },
      { enabled: false },
    )
    expect(testId(ended, 'schedule-summary').text()).toContain('Next run · None')
    expect(ended.text()).toContain('Ended · no runs will start')
  })

  it('edits the days and times of a times schedule', async () => {
    const wrapper = mountSchedule({ mode: 'times', weekdays: [4, 0], times: ['09:00', '17:00'] })
    await testId(wrapper, 'weekday-2').trigger('click')
    await testId(wrapper, 'weekday-0').trigger('click')
    await testId(wrapper, 'weekdays-weekdays').trigger('click')
    await testId(wrapper, 'add-time').trigger('click')
    await testId(wrapper, 'remove-time-0').trigger('click')
    expect(wrapper.emitted('update')).toEqual([
      ['weekdays', [0, 2, 4]],
      ['weekdays', [4]],
      ['weekdays', [0, 1, 2, 3, 4]],
      ['times', ['09:00', '17:00', '18:00']],
      ['times', ['17:00']],
    ])
    expect(testId(wrapper, 'weekday-0').attributes('aria-pressed')).toBe('true')
    expect(testId(wrapper, 'weekday-1').attributes('aria-pressed')).toBe('false')
    expect(testId(wrapper, 'later-runs').text()).toMatch(/^Then /)
  })

  it('caps the number of times and hides removal for the last one', () => {
    const many = Array.from({ length: 24 }, (_, hour) => `${String(hour).padStart(2, '0')}:00`)
    expect(
      testId(mountSchedule({ mode: 'times', times: many }), 'add-time').attributes('disabled'),
    ).toBeDefined()
    expect(
      mountSchedule({ mode: 'times', times: ['09:00'] })
        .find('[data-testid="remove-time-0"]')
        .exists(),
    ).toBe(false)
  })

  it('validates cron expressions, offers presets and warns about frequent runs', async () => {
    const invalid = mountSchedule({ mode: 'cron', cron_expression: 'not cron' })
    expect(testId(invalid, 'task-cron-error').text()).not.toBe('')
    await invalid
      .findAll('button')
      .find((button) => button.text() === 'Twice a day')
      ?.trigger('click')
    expect(invalid.emitted('update')).toEqual([['cron_expression', '0 9,17 * * *']])

    const frequent = mountSchedule({ mode: 'cron', cron_expression: '* * * * *' })
    expect(frequent.find('[data-testid="task-cron-error"]').exists()).toBe(false)
    expect(testId(frequent, 'schedule-summary').text()).toContain('up to 1440 runs a day')
    expect(frequent.text()).toContain('This runs very often.')
  })

  it('uses the interval fields for repeating schedules', () => {
    const wrapper = mountSchedule({
      mode: 'interval',
      window_enabled: true,
      window_start: 18,
      window_end: 9,
    })
    const interval = wrapper.getComponent({ name: 'ScheduleIntervalFields' })
    expect(interval.props('windowError')).not.toBe('')
    interval.vm.$emit('update', 'interval', '2h')
    expect(wrapper.emitted('update')).toEqual([['interval', '2h']])
  })

  it('checks the time zone and toggles the task', async () => {
    const wrapper = mountSchedule({ mode: 'times' }, { timezone: 'Mars/Base', enabled: false })
    expect(wrapper.text()).toContain('Enter a valid IANA time zone.')
    expect(wrapper.text()).toContain('Paused · no runs will start')
    await testId(wrapper, 'task-timezone').setValue('Europe/Berlin')
    await testId(wrapper, 'task-enabled').trigger('click')
    expect(wrapper.emitted('update:timezone')).toEqual([['Europe/Berlin']])
    expect(wrapper.emitted('update:enabled')).toEqual([[true]])
    expect(
      mountSchedule(
        {},
        { timezone: 'Mars/Base', errors: { timezone_name: 'Unknown zone' } },
      ).text(),
    ).toContain('Unknown zone')
  })
})
