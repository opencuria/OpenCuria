import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { buildStorageResource } from '@opencuria/client/types/runners.fixtures'

import RunnerStorageMemberCard from './RunnerStorageMemberCard.vue'

describe('RunnerStorageMemberCard', () => {
  it('describes the physical resource with its sizes and relations', () => {
    const wrapper = mount(RunnerStorageMemberCard, {
      props: {
        member: buildStorageResource({
          physical_id: '/var/lib/qcow/a.qcow2',
          kind: 'qcow2_overlay',
          state: 'in_use',
          allocated_bytes: 1024,
          logical_bytes: 2048,
          aliases: ['ws-1', 'disk-a'],
          dependencies: ['base.qcow2'],
          provenance: 'scan',
        }),
      },
    })
    const text = wrapper.text()
    expect(text).toContain('/var/lib/qcow/a.qcow2')
    expect(text).toContain('qcow2_overlay · Observed: in use · Managed')
    const sizes = wrapper.findAll('dl > div').map((row) => row.text())
    expect(sizes).toEqual([
      'Allocated1.0 KiB',
      'Logical2.0 KiB',
      'VirtualUnknown',
      'SharedUnknown',
      'ReclaimableUnknown',
    ])
    expect(text).toContain('Aliases: ws-1, disk-a')
    expect(text).toContain('Physical dependencies: base.qcow2')
    expect(text).toContain('Provenance: scan')
  })

  it('says None or Unknown for missing facts', () => {
    const text = mount(RunnerStorageMemberCard, {
      props: { member: buildStorageResource({ managed: false }) },
    }).text()
    expect(text).toContain('Unmanaged')
    expect(text).toContain('Aliases: None')
    expect(text).toContain('Physical dependencies: None')
    expect(text).toContain('Provenance: Unknown')
  })
})
