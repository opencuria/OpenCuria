import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import { dialogStubs, dropdownMenuStubs } from '@/components/ui/stubs.fixtures'
import ScheduledTaskDialogHeader from './ScheduledTaskDialogHeader.vue'

const stubs = {
  ...dialogStubs,
  ...dropdownMenuStubs,
  DropdownMenuItem: {
    inheritAttrs: false,
    props: ['disabled'],
    emits: ['select'],
    template:
      '<button type="button" v-bind="$attrs" :disabled="disabled" @click="$emit(\'select\')"><slot /></button>',
  },
  TabsList: { template: '<div><slot /></div>' },
  TabsTrigger: { template: '<button type="button"><slot /></button>' },
}

function mountHeader(isNew: boolean, busy = false) {
  return mount(ScheduledTaskDialogHeader, {
    props: { title: 'Weekly review', isNew, busy },
    global: { stubs },
  })
}

describe('ScheduledTaskDialogHeader', () => {
  it('offers delete and the run history for a saved task', async () => {
    const wrapper = mountHeader(false)
    expect(wrapper.text()).toContain('Weekly review')
    await wrapper.get('[data-testid="delete-task"]').trigger('click')
    await wrapper.get('[data-testid="task-runs-tab"]').trigger('click')
    await wrapper.get('[data-testid="task-settings-tab"]').trigger('click')
    await wrapper.get('[data-testid="close-task-dialog"]').trigger('click')
    expect(wrapper.emitted('delete')).toHaveLength(1)
    expect(wrapper.emitted('update:tab')).toEqual([['runs'], ['settings']])
    expect(wrapper.emitted('close')).toHaveLength(1)
  })

  it('has only settings for a new task', () => {
    const wrapper = mountHeader(true)
    expect(wrapper.find('[data-testid="task-actions"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="task-runs-tab"]').exists()).toBe(false)
  })

  it('cannot close or delete while saving', () => {
    const wrapper = mountHeader(false, true)
    expect(wrapper.get('[data-testid="close-task-dialog"]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-testid="delete-task"]').attributes('disabled')).toBeDefined()
  })
})
