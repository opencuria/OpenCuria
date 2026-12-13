import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import ScheduleIntro from './ScheduleIntro.vue'

describe('ScheduleIntro', () => {
  it('explains schedules and starts a new task', async () => {
    const wrapper = mount(ScheduleIntro)
    expect(wrapper.get('[data-testid="schedule-intro"]').text()).toContain(
      'Put an agent on a schedule',
    )
    await wrapper.get('[data-testid="schedule-intro-new"]').trigger('click')
    expect(wrapper.emitted('new')).toHaveLength(1)
  })

  it('lets clicks around the card reach the calendar', () => {
    const wrapper = mount(ScheduleIntro)
    expect(wrapper.classes()).toContain('pointer-events-none')
    expect(wrapper.get('[data-testid="schedule-intro"]').classes()).toContain('pointer-events-auto')
  })
})
