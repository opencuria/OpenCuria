import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { defaultScheduleDraft, type ScheduleDraft } from '@opencuria/chat-core/scheduleDrafts'

import { selectStubs } from '@/components/ui/stubs.fixtures'
import ScheduleIntervalFields from './ScheduleIntervalFields.vue'

function mountFields(overrides: Partial<ScheduleDraft> = {}, windowError = '', busy = false) {
  return mount(ScheduleIntervalFields, {
    props: {
      schedule: { ...defaultScheduleDraft('UTC'), interval: '30m', ...overrides },
      busy,
      windowError,
    },
    global: { stubs: selectStubs },
  })
}

function selects(wrapper: ReturnType<typeof mountFields>) {
  return wrapper.findAllComponents(selectStubs.Select)
}

describe('ScheduleIntervalFields', () => {
  it('reports interval and window changes as typed draft fields', async () => {
    const wrapper = mountFields({ window_enabled: true, window_start: 8, window_end: 18 })
    const [interval, start, end] = selects(wrapper)
    expect(interval?.props('modelValue')).toBe('30m')
    expect(start?.props('modelValue')).toBe('8')
    interval?.vm.$emit('update:modelValue', '1h')
    start?.vm.$emit('update:modelValue', '9')
    end?.vm.$emit('update:modelValue', '17')
    await wrapper.get('[data-testid="task-window-enabled"]').trigger('click')
    expect(wrapper.emitted('update')).toEqual([
      ['interval', '1h'],
      ['window_start', 9],
      ['window_end', 17],
      ['window_enabled', false],
    ])
  })

  it('offers start hours 00-23 and end hours 01-24', () => {
    const [, start, end] = selects(mountFields({ window_enabled: true }))
    const hours = (select: typeof start) =>
      select?.findAll('.option').map((option) => option.text())
    expect(hours(start)?.[0]).toBe('00:00')
    expect(hours(start)).toHaveLength(24)
    expect(hours(end)?.[0]).toBe('01:00')
    expect(hours(end)?.[23]).toBe('24:00')
  })

  it('locks the window hours until the window is on and shows its error only then', () => {
    const off = mountFields({ window_enabled: false }, 'End after start')
    const [, start, end] = selects(off)
    expect(start?.props('disabled')).toBe(true)
    expect(end?.props('disabled')).toBe(true)
    expect(off.text()).not.toContain('End after start')
    expect(mountFields({ window_enabled: true }, 'End after start').text()).toContain(
      'End after start',
    )
    expect(selects(mountFields({}, '', true))[0]?.props('disabled')).toBe(true)
  })
})
