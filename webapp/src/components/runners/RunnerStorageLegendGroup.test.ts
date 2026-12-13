import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { buildStorageWorkspace } from '@opencuria/client/types/runners.fixtures'

import type { StorageSlice } from '@/lib/runnerStorageChart'
import RunnerStorageLegendGroup from './RunnerStorageLegendGroup.vue'
import type { StorageLegendGroup } from './storageSliceText'

const GIB = 1024 ** 3

const IMAGE: StorageSlice = { key: 'image', label: 'node-dev', bytes: 2 * GIB }
const WORKSPACE: StorageSlice = {
  key: 'ws',
  label: 'Alpha',
  bytes: GIB,
  node: { key: 'ws', label: 'Alpha', column: 0, workspace: buildStorageWorkspace() },
}

function legend(overrides: Partial<StorageLegendGroup>): StorageLegendGroup {
  return {
    key: 'group',
    label: 'node-dev',
    bytes: 3 * GIB,
    children: [IMAGE, WORKSPACE],
    color: 'rgb(1, 2, 3)',
    description: 'Free space',
    ...overrides,
  }
}

function mountGroup(group: StorageLegendGroup, selectedKey: string | null = null) {
  return mount(RunnerStorageLegendGroup, { props: { group, capacity: 10 * GIB, selectedKey } })
}

describe('RunnerStorageLegendGroup', () => {
  it('summarises an image group and expands into the image and its workspaces', async () => {
    const wrapper = mountGroup(legend({}))
    const trigger = wrapper.get('button')
    expect(trigger.text()).toContain('Image + 1 workspaces')
    expect(trigger.text()).toContain('3.0 GiB')
    expect(trigger.text()).toContain('30.0%')
    expect(wrapper.find('[aria-label="Inspect storage Alpha"]').exists()).toBe(false)
    await trigger.trigger('click')
    expect(wrapper.get('[aria-label="Inspect storage node-dev"]').text()).toContain('Image itself')
    const workspace = wrapper.get('[aria-label="Inspect storage Alpha"]')
    expect(workspace.text()).toContain('Alpha')
    await workspace.trigger('click')
    expect(wrapper.emitted('select')).toEqual([[WORKSPACE]])
  })

  it('opens with the selected slice and marks it', () => {
    const wrapper = mountGroup(legend({}), 'ws')
    const workspace = wrapper.get('[aria-label="Inspect storage Alpha"]')
    expect(workspace.attributes('aria-pressed')).toBe('true')
    expect(workspace.classes()).toContain('bg-accent')
  })

  it('shows a partial share when a child size is unknown', () => {
    const wrapper = mountGroup(legend({ children: [IMAGE, { ...WORKSPACE, unknown: true }] }))
    expect(wrapper.get('button').text()).toContain('Partial')
  })

  it('shows Other and Free as plain rows', () => {
    const wrapper = mountGroup(legend({ label: 'Free', children: [], bytes: 5 * GIB }))
    expect(wrapper.find('button').exists()).toBe(false)
    expect(wrapper.text()).toContain('Free')
    expect(wrapper.text()).toContain('5.0 GiB')
    expect(wrapper.text()).toContain('50.0%')
    expect(wrapper.find('[title="Free space"]').exists()).toBe(true)
  })
})
