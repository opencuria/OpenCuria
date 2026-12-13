import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { HardDrive } from '@lucide/vue'
import type { VmSystemMetrics } from '@opencuria/client/types/runners'
import {
  buildStorageGeneration,
  buildStorageResource,
  buildStorageWorkspace,
} from '@opencuria/client/types/runners.fixtures'

import type { RunnerTopologyNode } from '@/lib/runnerTopology'
import RunnerTopologyNodeCard, { type NodeRelation } from './RunnerTopologyNodeCard.vue'

const GIB = 1024 ** 3

interface CardOptions {
  recent?: boolean
  vmMetrics?: Record<string, VmSystemMetrics>
  metricsTimestamp?: string
  relations?: NodeRelation[]
}

function mountCard(node: RunnerTopologyNode, options: CardOptions = {}) {
  return mount(RunnerTopologyNodeCard, {
    props: { node, icon: HardDrive, recent: true, relations: [], ...options },
  })
}

const RUNNING_VM: RunnerTopologyNode = {
  key: 'vm',
  label: 'Alpha',
  column: 0,
  resource: buildStorageResource({ kind: 'qemu_vm', state: 'running', allocated_bytes: GIB }),
  workspace: buildStorageWorkspace({ id: 'ws-1', status: 'running' }),
}

describe('RunnerTopologyNodeCard', () => {
  it('shows kind, observed state, allocation and a plausible VM sample', () => {
    const wrapper = mountCard(RUNNING_VM, {
      vmMetrics: {
        'ws-1': { cpu_usage_percent: 37.6, ram_used_bytes: GIB, ram_total_bytes: 4 * GIB },
      },
      metricsTimestamp: '2026-10-01T10:00:00Z',
    })
    const text = wrapper.text()
    expect(text).toContain('qemu vm')
    expect(text).toContain('running')
    expect(text).toContain('1.0 GiB allocated')
    expect(text).toContain('VM CPU 38% · RAM 1.0 GiB / 4.0 GiB')
    expect(wrapper.find('[title="VM sample: 2026-10-01T10:00:00Z"]').exists()).toBe(true)
    expect(wrapper.find('.bg-success').exists()).toBe(true)
    expect(text).not.toContain('Lifecycle')
  })

  it('drops implausible VM samples and dims stale observations', () => {
    const wrapper = mountCard(RUNNING_VM, {
      recent: false,
      vmMetrics: { 'ws-1': { cpu_usage_percent: 140, ram_used_bytes: 1, ram_total_bytes: 2 } },
    })
    expect(wrapper.text()).not.toContain('VM CPU')
    expect(wrapper.find('.bg-success').exists()).toBe(false)
    expect(wrapper.find('[title^="Last confirmed observed state"]').exists()).toBe(true)
  })

  it('flags a lifecycle that differs from what the runner observed', () => {
    const wrapper = mountCard({
      key: 'gen',
      label: 'node-dev',
      column: 1,
      generation: buildStorageGeneration({
        status: 'deleting',
        observed_state: 'present',
        size_bytes: 3 * GIB,
        size_source: 'qemu-img',
        is_latest: true,
      }),
    })
    expect(wrapper.text()).toContain('Lifecycle deleting · Observed present')
    expect(wrapper.text()).toContain('3.0 GiB image (qemu-img)')
    expect(wrapper.get('[title="No physical resource confirmed"]').text()).toBe('Latest')
  })

  it('shows the image size only when it differs from the allocation', () => {
    const generation = buildStorageGeneration({ size_bytes: GIB, size_source: 'scan' })
    const resource = buildStorageResource({ allocated_bytes: GIB })
    const same = mountCard({ key: 'g', label: 'g', column: 1, generation, resource })
    expect(same.text()).toContain('1.0 GiB allocated')
    expect(same.text()).not.toContain('image (scan)')
  })

  it('sums workspace storage and lists relations for narrow maps', () => {
    const wrapper = mountCard(
      {
        key: 'ws',
        label: 'Beta',
        column: 0,
        storage: {
          resources: [],
          allocatedBytes: 2 * GIB,
          logicalBytes: null,
          virtualBytes: 20 * GIB,
          unknownCount: 1,
        },
      },
      {
        relations: [
          { to: 'img', usage: true, label: 'node-dev' },
          { to: 'base', usage: false, label: 'base.qcow2' },
        ],
      },
    )
    const text = wrapper.text()
    expect(text).toContain('Used 2.0 GiB · partial (1 unknown)')
    expect(text).toContain('Disk capacity 20.0 GiB')
    expect(text).toContain('Uses image (domain): node-dev')
    expect(text).toContain('Depends on: base.qcow2')
    expect(text).not.toContain('allocated')
  })
})
