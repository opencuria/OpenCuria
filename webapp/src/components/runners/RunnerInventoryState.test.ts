import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import type { RunnerStorageRuntime } from '@opencuria/client/types/runners'
import { buildStorageResource, buildStorageRuntime } from '@opencuria/client/types/runners.fixtures'

import RunnerInventoryState from './RunnerInventoryState.vue'

async function openState(
  runtimes: RunnerStorageRuntime[],
  { uncertain = false, snapshotId = 7 }: { uncertain?: boolean; snapshotId?: number | null } = {},
) {
  const wrapper = mount(RunnerInventoryState, {
    props: { state: 'Inventory partial', uncertain, snapshotId, runtimes },
  })
  await wrapper.get('button').trigger('click')
  return wrapper
}

describe('RunnerInventoryState', () => {
  it('summarises each runtime scan and counts measured managed sizes', async () => {
    const wrapper = await openState([
      buildStorageRuntime({
        fresh: true,
        collected_at: '2026-10-01T10:00:00Z',
        diagnostics: {
          collected_at: '2026-10-01T10:00:00Z',
          complete: true,
          foreign_resource_count: 2,
          errors: [],
        },
        resources: [
          buildStorageResource({ physical_id: 'a', logical_bytes: 10 }),
          buildStorageResource({ physical_id: 'b', logical_bytes: null }),
          buildStorageResource({ physical_id: 'c', managed: false, logical_bytes: 5 }),
        ],
      }),
    ])
    const text = wrapper.text()
    expect(text).toContain('Snapshot 7')
    expect(text).toContain('Recent confirmed inventory')
    expect(text).toContain('Collected 2026-10-01T10:00:00Z · Received Unknown')
    expect(text).toContain('Latest scan complete · Foreign resources: 2')
    expect(text).toContain('Managed logical sizes: 1 measured · 1 unknown')
  })

  it('warns about uncertain inventories and lists scan errors', async () => {
    const wrapper = await openState(
      [
        buildStorageRuntime({ fresh: false, diagnostics: null }),
        buildStorageRuntime({
          diagnostics: {
            collected_at: '2026-10-01T10:00:00Z',
            complete: false,
            foreign_resource_count: 0,
            errors: ['qemu-img failed'],
          },
        }),
      ],
      { uncertain: true, snapshotId: null },
    )
    expect(wrapper.get('button span').classes()).toContain('text-warning')
    expect(wrapper.text()).toContain('Snapshot Unknown')
    expect(wrapper.text()).toContain('Stale / unknown inventory')
    expect(wrapper.text()).toContain('partial / unavailable · Foreign resources: Unknown')
    expect(wrapper.get('[role="alert"]').text()).toBe('qemu-img failed')
  })
})
