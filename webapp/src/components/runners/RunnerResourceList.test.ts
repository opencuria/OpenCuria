import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { buildStorageResource } from '@opencuria/client/types/runners.fixtures'

import type { RunnerTopologyNode } from '@/lib/runnerTopology'
import RunnerResourceList from './RunnerResourceList.vue'

const NODES: RunnerTopologyNode[] = [
  {
    key: 'vm',
    label: 'workspace-vm',
    column: 0,
    resource: buildStorageResource({ kind: 'vm', state: 'running', managed: true }),
  },
  {
    key: 'disk',
    label: 'orphan.qcow2',
    column: 2,
    resource: buildStorageResource({ kind: 'qcow2', managed: false, allocated_bytes: 1024 ** 3 }),
  },
]

describe('RunnerResourceList', () => {
  it('stays collapsed unless asked to open', async () => {
    const wrapper = mount(RunnerResourceList, { props: { nodes: NODES, defaultOpen: false } })
    expect(wrapper.get('button').text()).toContain('Physical resources · 2')
    expect(wrapper.find('[aria-label="Inspect resource workspace-vm"]').exists()).toBe(false)
    await wrapper.get('button').trigger('click')
    expect(wrapper.find('[aria-label="Inspect resource workspace-vm"]').exists()).toBe(true)
  })

  it('describes each resource and selects it', async () => {
    const wrapper = mount(RunnerResourceList, { props: { nodes: NODES, defaultOpen: true } })
    const vm = wrapper.get('[aria-label="Inspect resource workspace-vm"]')
    expect(vm.text()).toContain('vm · Managed')
    expect(vm.text()).toContain('running')
    const disk = wrapper.get('[aria-label="Inspect resource orphan.qcow2"]')
    expect(disk.text()).toContain('qcow2 · Unmanaged / unknown')
    expect(disk.text()).toContain('1.0 GiB')
    await disk.trigger('click')
    expect(wrapper.emitted('select')).toEqual([[NODES[1]]])
  })
})
