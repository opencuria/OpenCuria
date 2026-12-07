import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import { formatMinutes } from '@/lib/scheduleCalendar'
import ScheduleBlockLabel from './ScheduleBlockLabel.vue'
import { calendarBlock, occurrence } from './calendarBlocks.fixtures'

describe('ScheduleBlockLabel', () => {
  it('shows the start time and name of a single run with its status icon', () => {
    const wrapper = mount(ScheduleBlockLabel, {
      props: {
        block: calendarBlock([occurrence('2026-12-07T09:00:00Z', 'error')]),
        name: 'Triage',
      },
    })
    expect(wrapper.text()).toBe(`${formatMinutes(540)}Triage`)
    expect(wrapper.find('svg.text-destructive').exists()).toBe(true)
  })

  it('has no icon for a planned run', () => {
    const wrapper = mount(ScheduleBlockLabel, {
      props: { block: calendarBlock([occurrence('2026-12-07T09:00:00Z')]), name: 'Triage' },
    })
    expect(wrapper.find('svg').exists()).toBe(false)
  })

  it('summarises a series and counts its failures', () => {
    const block = calendarBlock([
      occurrence('2026-12-07T09:00:00Z', 'succeeded'),
      occurrence('2026-12-07T09:30:00Z', 'error'),
      occurrence('2026-12-07T10:00:00Z', 'error'),
    ])
    const wrapper = mount(ScheduleBlockLabel, { props: { block, name: 'Poll' } })
    expect(wrapper.text()).toBe('Poll · every 30 min')
    expect(wrapper.get('[title]').attributes('title')).toBe(
      `${formatMinutes(540)}–${formatMinutes(600)} · every 30 min · 2 failed`,
    )
    expect(wrapper.find('svg.text-destructive').exists()).toBe(true)
    const clean = calendarBlock([
      occurrence('2026-12-07T09:00:00Z', 'succeeded'),
      occurrence('2026-12-07T09:30:00Z', 'succeeded'),
    ])
    expect(
      mount(ScheduleBlockLabel, { props: { block: clean, name: 'Poll' } })
        .get('[title]')
        .attributes('title'),
    ).not.toContain('failed')
  })
})
