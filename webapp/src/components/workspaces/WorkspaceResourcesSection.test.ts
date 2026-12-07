import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import type { QemuResourceLimits } from '@opencuria/chat-core/workspaceCreation'

import WorkspaceResourcesSection from './WorkspaceResourcesSection.vue'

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

type Values = Record<'vcpus' | 'memoryMb' | 'diskSizeGb' | 'desktopWidth' | 'desktopHeight', number>

function mountSection(values: Partial<Values> = {}, disabled = false) {
  const initial: Values = {
    vcpus: 2,
    memoryMb: 4096,
    diskSizeGb: 20,
    desktopWidth: 1920,
    desktopHeight: 1080,
    ...values,
  }
  const handlers = Object.fromEntries(
    Object.keys(initial).map((key) => [
      `onUpdate:${key}`,
      (value: number) => wrapper.setProps({ [key]: value }),
    ]),
  )
  const wrapper = mount(WorkspaceResourcesSection, {
    props: { limits: LIMITS, disabled, ...initial, ...handlers },
  })
  return wrapper
}

describe('WorkspaceResourcesSection', () => {
  it('edits memory in GiB and stores MiB', async () => {
    const wrapper = mountSection()
    const memory = wrapper.get('#edit-workspace-memory')
    expect((memory.element as HTMLInputElement).value).toBe('4')
    await memory.setValue('6.5')
    expect(wrapper.props('memoryMb')).toBe(6656)
    await wrapper.get('[aria-label="CPU"]').setValue('4')
    await wrapper.get('#edit-workspace-disk').setValue('50')
    expect(wrapper.props()).toMatchObject({ vcpus: 4, diskSizeGb: 50 })
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
  })

  it('names the runner limits when a value leaves them', () => {
    const wrapper = mountSection({ vcpus: 16 })
    expect(wrapper.get('[role="alert"]').text()).toBe(
      'Allowed: 1–8 vCPUs, 1–16 GiB memory, 10–200 GiB storage.',
    )
    expect(wrapper.get('#edit-workspace-vcpus').attributes('aria-invalid')).toBe('true')
  })

  it('requires an even desktop size within bounds', async () => {
    const wrapper = mountSection({ desktopWidth: 1921 })
    expect(wrapper.get('[role="alert"]').text()).toContain('Desktop size: even values')
    expect(wrapper.get('[aria-label="Desktop width"]').attributes('aria-invalid')).toBe('true')
    await wrapper.get('[aria-label="Desktop width"]').setValue('1280')
    expect(wrapper.props('desktopWidth')).toBe(1280)
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
  })

  it('exposes the storage field and locks everything while saving', () => {
    const wrapper = mountSection({}, true)
    expect(wrapper.vm.diskInput()).toBe(wrapper.get('#edit-workspace-disk').element)
    for (const input of wrapper.findAll('input')) expect(input.attributes('disabled')).toBeDefined()
  })
})
