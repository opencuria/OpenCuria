import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import WorkspaceDraftAccess from './WorkspaceDraftAccess.vue'

const SelectionStub = {
  name: 'WorkspacePluginCredentialSelection',
  props: ['pluginIds', 'credentialIds', 'active'],
  emits: [
    'update:pluginIds',
    'update:credentialIds',
    'validity-change',
    'add-credential',
    'reconnect-credential',
  ],
  template: '<div />',
}

function mountAccess(draftError: string | null = null) {
  const wrapper = mount(WorkspaceDraftAccess, {
    props: {
      active: true,
      draftError,
      pluginIds: [],
      credentialIds: [],
      'onUpdate:pluginIds': (value: string[]) => wrapper.setProps({ pluginIds: value }),
      'onUpdate:credentialIds': (value: string[]) => wrapper.setProps({ credentialIds: value }),
    },
    global: { stubs: { WorkspacePluginCredentialSelection: SelectionStub } },
  })
  return wrapper
}

describe('WorkspaceDraftAccess', () => {
  it('binds the selection and passes validity on', async () => {
    const wrapper = mountAccess()
    const selection = wrapper.getComponent(SelectionStub)
    expect(selection.props('active')).toBe(true)
    selection.vm.$emit('update:pluginIds', ['p1'])
    selection.vm.$emit('update:credentialIds', ['c1'])
    selection.vm.$emit('validity-change', false)
    await wrapper.vm.$nextTick()
    expect(wrapper.props('pluginIds')).toEqual(['p1'])
    expect(wrapper.props('credentialIds')).toEqual(['c1'])
    expect(wrapper.emitted('validity-change')).toEqual([[false]])
  })

  it('leaves for adding or reconnecting a credential', () => {
    const wrapper = mountAccess()
    const selection = wrapper.getComponent(SelectionStub)
    selection.vm.$emit('add-credential', 'service-1')
    selection.vm.$emit('add-credential', null)
    selection.vm.$emit('reconnect-credential', 'cred-9')
    expect(wrapper.emitted('credentials')).toEqual([
      [{ serviceId: 'service-1' }],
      [{}],
      [{ reconnectId: 'cred-9' }],
    ])
  })

  it('says why the draft could not be saved', () => {
    expect(mountAccess('Storage full').get('[role="alert"]').text()).toBe('Storage full')
    expect(mountAccess().find('[role="alert"]').exists()).toBe(false)
  })
})
