import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import { ALL_WORKSPACES, BROWSER_ZONE } from '@/lib/scheduleCalendar'
import { selectStubs } from '@/components/ui/stubs.fixtures'
import ScheduleToolbar from './ScheduleToolbar.vue'

function mountToolbar(
  props: { showsToday?: boolean; singleDay?: boolean; workspaces?: number } = {},
) {
  const wrapper = mount(ScheduleToolbar, {
    props: {
      showsToday: props.showsToday ?? false,
      singleDay: props.singleDay ?? false,
      rangeLabel: 'Dec 7 – 13',
      zone: 'Europe/Berlin',
      browserZone: 'Europe/Berlin',
      zoneOptions: ['UTC', 'America/New_York'],
      workspaces: Array.from({ length: props.workspaces ?? 2 }, (_, index) => ({
        id: `ws-${String(index)}`,
        name: `Workspace ${String(index)}`,
      })),
      colors: new Map([['ws-0', 'red']]),
      zoneChoice: BROWSER_ZONE,
      workspaceFilter: ALL_WORKSPACES,
      'onUpdate:zoneChoice': (value: string) => wrapper.setProps({ zoneChoice: value }),
      'onUpdate:workspaceFilter': (value: string) => wrapper.setProps({ workspaceFilter: value }),
    },
    global: { stubs: selectStubs },
  })
  return wrapper
}

describe('ScheduleToolbar', () => {
  it('navigates by week and back to today', async () => {
    const wrapper = mountToolbar()
    expect(wrapper.get('[data-testid="schedule-range"]').text()).toBe('Dec 7 – 13')
    expect(wrapper.get('[data-testid="schedule-prev"]').attributes('aria-label')).toBe(
      'Previous week',
    )
    await wrapper.get('[data-testid="schedule-prev"]').trigger('click')
    await wrapper.get('[data-testid="schedule-next"]').trigger('click')
    await wrapper.get('[data-testid="schedule-today"]').trigger('click')
    expect(wrapper.emitted('navigate')).toEqual([[-1], [1]])
    expect(wrapper.emitted('today')).toHaveLength(1)
  })

  it('pages by day on narrow screens and disables Today when it is shown', () => {
    const wrapper = mountToolbar({ singleDay: true, showsToday: true })
    expect(wrapper.get('[data-testid="schedule-next"]').attributes('aria-label')).toBe('Next day')
    expect(wrapper.get('[data-testid="schedule-today"]').attributes('disabled')).toBeDefined()
  })

  it('chooses the time zone and filters by workspace', async () => {
    const wrapper = mountToolbar()
    const [zone, filter] = wrapper.findAllComponents(selectStubs.Select)
    expect(zone?.findAll('.option').map((option) => option.text())).toEqual([
      'Browser · Europe/Berlin',
      'UTC',
      'America/New_York',
    ])
    zone?.vm.$emit('update:modelValue', 'UTC')
    filter?.vm.$emit('update:modelValue', 'ws-1')
    await wrapper.vm.$nextTick()
    expect(wrapper.props('zoneChoice')).toBe('UTC')
    expect(wrapper.props('workspaceFilter')).toBe('ws-1')
    expect(filter?.findAll('.option').map((option) => option.text())).toEqual([
      'All workspaces',
      'Workspace 0',
      'Workspace 1',
    ])
  })

  it('needs no workspace filter for a single workspace', () => {
    expect(mountToolbar({ workspaces: 1 }).findAllComponents(selectStubs.Select)).toHaveLength(1)
  })
})
