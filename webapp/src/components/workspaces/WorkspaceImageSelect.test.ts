import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import { selectStubs } from '@/components/ui/stubs.fixtures'
import WorkspaceImageSelect from './WorkspaceImageSelect.vue'
import { imageSelectEntries, type ImageSelectEntry } from './workspaceImageEntries'

const ENTRIES: ImageSelectEntry[] = imageSelectEntries({
  definitions: [
    {
      kind: 'definition',
      value: 'img-1',
      label: 'Ubuntu',
      definitionId: 'def-1',
      runnerBuilds: [],
      guestOs: 'windows',
      minimums: null,
    },
  ],
  captured: [],
})

describe('WorkspaceImageSelect', () => {
  it('groups images under labels and binds the choice', async () => {
    const wrapper = mount(WorkspaceImageSelect, {
      props: {
        entries: ENTRIES,
        missing: false,
        modelValue: '',
        'onUpdate:modelValue': (value: string) => wrapper.setProps({ modelValue: value }),
      },
      global: { stubs: { ...selectStubs, SelectLabel: { template: '<b><slot /></b>' } } },
    })
    expect(wrapper.get('b').text()).toContain('Organization Images')
    const options = wrapper.findAll('.option')
    expect(options.map((option) => option.attributes('data-value'))).toEqual(['img-1'])
    expect(options[0]?.text()).toMatch(/^● Ubuntu\s+Windows/)
    wrapper.getComponent(selectStubs.Select).vm.$emit('update:modelValue', 'img-1')
    await wrapper.vm.$nextTick()
    expect(wrapper.props('modelValue')).toBe('img-1')
    expect(wrapper.text()).not.toContain('No active organization')
  })

  it('says when no image can be selected', () => {
    const wrapper = mount(WorkspaceImageSelect, {
      props: { entries: [], missing: true, modelValue: '' },
      global: { stubs: { ...selectStubs, SelectLabel: true } },
    })
    expect(wrapper.text()).toContain('No active organization or captured images are available.')
  })
})
