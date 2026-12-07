import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import type { QemuResourceLimits } from '@opencuria/chat-core/workspaceCreation'

import { selectStubs } from '@/components/ui/stubs.fixtures'
import CreateWorkspaceAdvanced from './CreateWorkspaceAdvanced.vue'
import QemuResourceSlider from './QemuResourceSlider.vue'

const LIMITS: QemuResourceLimits = {
  minVcpus: 1,
  maxVcpus: 8,
  defaultVcpus: 2,
  minMemoryMb: 1024,
  maxMemoryMb: 16384,
  defaultMemoryMb: 4096,
  minDiskSizeGb: 10,
  maxDiskSizeGb: 200,
  defaultDiskSizeGb: 20,
}

function mountAdvanced(props: { captured?: boolean; fromImage?: boolean; runners?: number } = {}) {
  const wrapper = mount(CreateWorkspaceAdvanced, {
    props: {
      captured: props.captured ?? false,
      fromImage: props.fromImage ?? false,
      runnerOptions: Array.from({ length: props.runners ?? 2 }, (_, index) => ({
        value: `r${String(index)}`,
        label: `Runner ${String(index)}`,
      })),
      limits: LIMITS,
      runnerId: 'r0',
      vcpus: 2,
      memoryMb: 4096,
      diskSizeGb: 20,
      'onUpdate:runnerId': (value: string) => wrapper.setProps({ runnerId: value }),
      'onUpdate:vcpus': (value: number) => wrapper.setProps({ vcpus: value }),
    },
    global: { stubs: selectStubs },
  })
  return wrapper
}

describe('CreateWorkspaceAdvanced', () => {
  it('chooses a runner and sizes the VM within the runner limits', async () => {
    const wrapper = mountAdvanced()
    expect(wrapper.text()).toContain('Only online runners are available.')
    const select = wrapper.getComponent(selectStubs.Select)
    expect(select.props('disabled')).toBe(false)
    select.vm.$emit('update:modelValue', 'r1')
    const sliders = wrapper.findAllComponents(QemuResourceSlider)
    expect(
      sliders.map((slider) => [
        slider.props('label'),
        slider.props('min'),
        slider.props('max'),
        slider.props('step'),
      ]),
    ).toEqual([
      ['vCPU', 1, 8, 1],
      ['RAM (MiB)', 1024, 16384, 256],
      ['Storage (GiB)', 10, 200, 1],
    ])
    await sliders[0]?.find('input').setValue('4')
    expect(wrapper.props()).toMatchObject({ runnerId: 'r1', vcpus: 4 })
  })

  it('narrows runners to those with the image and locks a single choice', () => {
    const wrapper = mountAdvanced({ fromImage: true, runners: 1 })
    expect(wrapper.text()).toContain('Only online runners with the selected image are available.')
    expect(wrapper.getComponent(selectStubs.Select).props('disabled')).toBe(true)
  })

  it('keeps runner and resources of a captured image', () => {
    const wrapper = mountAdvanced({ captured: true })
    expect(wrapper.text()).toContain('Advanced options are disabled.')
    expect(wrapper.findComponent(QemuResourceSlider).exists()).toBe(false)
  })
})
