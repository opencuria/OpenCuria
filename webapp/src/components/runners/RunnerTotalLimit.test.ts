import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import RunnerTotalLimit from './RunnerTotalLimit.vue'

function mountTotal(props: { host?: number | null; unlimited?: boolean; note?: string } = {}) {
  const wrapper = mount(RunnerTotalLimit, {
    props: {
      title: 'Active vCPUs',
      step: 2,
      sliderMax: 64,
      host: 16,
      disabled: false,
      total: 32,
      unlimited: false,
      ...props,
      'onUpdate:total': (value: number) => wrapper.setProps({ total: value }),
      'onUpdate:unlimited': (value: boolean) => wrapper.setProps({ unlimited: value }),
    },
  })
  return wrapper
}

describe('RunnerTotalLimit', () => {
  it('marks the host capacity on the scale and edits the total', async () => {
    const wrapper = mountTotal({ note: 'Counts running workspaces.' })
    expect(wrapper.text()).toContain('Counts running workspaces.')
    expect(wrapper.text()).toContain('host 16')
    const marker = wrapper.get('.bg-primary.w-px').element as HTMLElement
    expect(marker.style.left).toBe('25%')
    await wrapper.get('input[type="number"]').setValue('40')
    expect(wrapper.props('total')).toBe(40)
    expect(mountTotal({ host: 128 }).get('.bg-primary.w-px').attributes('style')).toContain(
      'left: 100%',
    )
  })

  it('hides the scale for an unlimited total and toggles it', async () => {
    const wrapper = mountTotal()
    await wrapper.get('[role="checkbox"]').trigger('click')
    expect(wrapper.props('unlimited')).toBe(true)
    expect(wrapper.find('input[type="range"]').exists()).toBe(false)
  })

  it('has no marker when the host does not report its capacity', () => {
    const wrapper = mountTotal({ host: null })
    expect(wrapper.find('.bg-primary.w-px').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('host')
  })
})
