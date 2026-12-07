import { flushPromises, mount } from '@vue/test-utils'
import { expect, it } from 'vitest'
import RunnerDependencyMap from './RunnerDependencyMap.vue'
import {
  buildStorageGeneration,
  buildStorageResource,
  buildStorageRuntime,
  buildStorageWorkspace,
} from '@opencuria/client/types/runners.fixtures'
import { nth, present } from '@/components/queries.fixtures'

const generations = [
  buildStorageGeneration({
    id: 'g',
    name: 'Base image',
    status: 'ready',
    observed_state: 'unknown',
    dependencies: [
      buildStorageWorkspace({
        id: 'ws',
        name: 'My workspace',
        status: 'stopped',
        observed_state: 'unknown',
      }),
    ],
  }),
]
it('offers keyboard-accessible selection and distinguishes lifecycle, observation and domain usage', async () => {
  const wrapper = mount(RunnerDependencyMap, { props: { runtimes: [], generations } })
  await flushPromises()
  const button = wrapper.get('button[aria-label="Inspect My workspace"]')
  expect(button.attributes('aria-pressed')).toBe('false')
  await button.trigger('click')
  expect(button.attributes('aria-pressed')).toBe('true')
  expect(wrapper.emitted('select')?.[0]?.[0]).toMatchObject({
    label: 'My workspace',
    column: 0,
    workspace: { id: 'ws' },
  })
  expect(wrapper.text()).toContain('Observed: unknown')
  expect(wrapper.text()).toContain('Lifecycle ready · Observed unknown')
  expect(wrapper.get('ul[aria-label="Dependency relationships"]').text()).toContain(
    'not a confirmed physical edge',
  )
  await wrapper.get('input').setValue('g')
  expect(wrapper.text()).toContain('1 matches')
  expect(wrapper.find('button[aria-label="Inspect My workspace"]').exists()).toBe(true)
  await wrapper.get('input').setValue('not found')
  expect(wrapper.text()).toContain('0 matches')
  expect(wrapper.find('button[aria-label="Inspect Base image"]').exists()).toBe(false)
  wrapper.unmount()
})
it('discloses other resource count without showing raw IDs, while retaining linked unresolved targets', async () => {
  const runtimes = [
    buildStorageRuntime({
      resources: [
        buildStorageResource({
          physical_id: 'workspace-physical',
          kind: 'workspace',
          workspace: buildStorageWorkspace({ id: 'ws', name: 'Active' }),
          dependencies: ['missing'],
        }),
        buildStorageResource({ physical_id: '/private/disks/loose', kind: 'disk' }),
      ],
    }),
  ]
  const wrapper = mount(RunnerDependencyMap, { props: { runtimes, generations: [] } })
  await flushPromises()
  expect(wrapper.text()).toContain('Other resources (2)')
  expect(wrapper.text()).toContain('Unresolved · missing')
  expect(wrapper.text()).not.toContain('/private/disks')
  expect(wrapper.find('button[aria-label="Inspect loose"]').exists()).toBe(false)
  await present(
    wrapper.findAll('button').find((b) => b.text().includes('Other resources (2)')),
  ).trigger('click')
  expect(wrapper.find('button[aria-label="Inspect loose"]').exists()).toBe(true)
  wrapper.unmount()
})

it('shows valid normalized VM telemetry only on physical QEMU workspace nodes', async () => {
  const vmWorkspace = buildStorageWorkspace({ id: 'ws', name: 'VM', status: 'running' })
  const runtimes = [
    buildStorageRuntime({
      resources: [
        buildStorageResource({
          physical_id: 'vm',
          kind: 'workspace',
          workspace: vmWorkspace,
          state: 'running',
          dependencies: ['disk'],
        }),
        buildStorageResource({
          physical_id: 'disk',
          kind: 'disk',
          workspace: vmWorkspace,
          state: 'present',
          allocated_bytes: 2048,
        }),
      ],
    }),
  ]
  const sample = {
    cpu_usage_percent: 25,
    ram_used_bytes: 1024,
    ram_total_bytes: 4096,
    disk_used_bytes: 0,
    disk_total_bytes: 4096,
  }
  const wrapper = mount(RunnerDependencyMap, {
    props: {
      runtimes,
      generations: [],
      vmMetrics: { ws: sample },
      metricsTimestamp: '2026-10-03T09:00:00Z',
    },
  })
  await flushPromises()
  expect(wrapper.get('button[aria-label="Inspect VM"]').text()).toContain(
    'VM CPU 25% · RAM 1.0 KiB / 4.0 KiB',
  )
  expect(wrapper.find('button[aria-label="Inspect VM · Workspace disk"]').exists()).toBe(false)
  expect(wrapper.get('button[aria-label="Inspect VM"]').text()).toContain('Used 2.0 KiB')
  expect(wrapper.find('.topology-columns.grid-cols-2').exists()).toBe(true)
  expect(wrapper.find('section[aria-label="Other resources"]').exists()).toBe(false)
  await wrapper.setProps({ vmMetrics: { ws: { ...sample, cpu_usage_percent: 250 } } })
  expect(wrapper.text()).not.toContain('VM CPU')
  await wrapper.setProps({ vmMetrics: { ws: { ...sample, ram_used_bytes: -1 } } })
  expect(wrapper.text()).not.toContain('VM CPU')
  // The runner reports each counter only when it could read it.
  await wrapper.setProps({ vmMetrics: { ws: { ram_used_bytes: 1024, ram_total_bytes: 4096 } } })
  expect(wrapper.text()).not.toContain('VM CPU')
  await wrapper.setProps({ vmMetrics: { ws: { cpu_usage_percent: 25, ram_total_bytes: 4096 } } })
  expect(wrapper.text()).not.toContain('VM CPU')
  await wrapper.setProps({ vmMetrics: { ws: sample } })
  expect(wrapper.text()).toContain('VM CPU 25%')
  wrapper.unmount()
})

it('does not color cached observed states as current or show telemetry on an exited VM', async () => {
  const runtimes = [
    buildStorageRuntime({
      fresh: false,
      resources: [
        buildStorageResource({
          physical_id: 'vm',
          kind: 'workspace',
          workspace: buildStorageWorkspace({ id: 'ws', name: 'Cached VM' }),
          state: 'running',
        }),
      ],
    }),
  ]
  const wrapper = mount(RunnerDependencyMap, { props: { runtimes, generations: [] } })
  expect(wrapper.get('button[aria-label="Inspect Cached VM"]').find('.bg-success').exists()).toBe(
    false,
  )
  expect(wrapper.find('[title="Last confirmed observed state: running"]').exists()).toBe(true)
  await wrapper.setProps({ runtimes: [{ ...nth(runtimes, 0), fresh: true }] })
  expect(wrapper.get('button[aria-label="Inspect Cached VM"]').find('.bg-success').exists()).toBe(
    true,
  )
  await wrapper.setProps({
    runtimes: [
      {
        ...nth(runtimes, 0),
        resources: [{ ...nth(nth(runtimes, 0).resources, 0), state: 'exited' }],
      },
    ],
    vmMetrics: {
      ws: {
        cpu_usage_percent: 1,
        ram_used_bytes: 100,
        ram_total_bytes: 1000,
        disk_used_bytes: 100,
        disk_total_bytes: 1000,
      },
    },
  })
  expect(wrapper.text()).not.toContain('VM CPU')
  wrapper.unmount()
})
