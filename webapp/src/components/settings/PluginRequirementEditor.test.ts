import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { emptyRequirementForm, type PluginRequirementForm } from '@opencuria/chat-core/pluginForms'

import { selectStubs } from '@/components/ui/stubs.fixtures'
import { service } from './PluginEditorDialog.fixtures'
import PluginRequirementEditor from './PluginRequirementEditor.vue'

const SERVICES = [
  service({ id: 'svc-gh', name: 'GitHub' }),
  service({ id: 'svc-notion', name: 'Notion', credential_type: 'mcp_oauth' }),
]
const CREDENTIALS = [{ id: 'c1', name: 'Team token', service_id: 'svc-gh', service_name: 'GitHub' }]

function mountEditor(overrides: Partial<PluginRequirementForm> = {}, errors: string[] = []) {
  const wrapper = mount(PluginRequirementEditor, {
    props: {
      index: 0,
      services: SERVICES,
      credentials: CREDENTIALS,
      errors,
      disabled: false,
      modelValue: { ...emptyRequirementForm(), reqKey: 'token', serviceId: 'svc-gh', ...overrides },
      'onUpdate:modelValue': (value: PluginRequirementForm) =>
        wrapper.setProps({ modelValue: value }),
    },
    global: { stubs: selectStubs },
  })
  return wrapper
}

function selects(wrapper: ReturnType<typeof mountEditor>) {
  return wrapper.findAllComponents(selectStubs.Select)
}

describe('PluginRequirementEditor', () => {
  it('lists services, OAuth marked, and reports the chosen one', () => {
    const wrapper = mountEditor()
    const [service] = selects(wrapper)
    expect(service?.findAll('.option').map((option) => option.text())).toEqual([
      'GitHub',
      'Notion · OAuth',
    ])
    service?.vm.$emit('update:modelValue', 'svc-notion')
    service?.vm.$emit('update:modelValue', 42)
    expect(wrapper.emitted('service')).toEqual([['svc-notion'], ['']])
  })

  it('fixes a credential or lets each workspace add its own', () => {
    const wrapper = mountEditor()
    const [, credential] = selects(wrapper)
    expect(credential?.props('modelValue')).toBe('__each_workspace__')
    expect(credential?.findAll('.option').map((option) => option.text())).toEqual([
      'Each workspace adds its own',
      'Always use “Team token”',
    ])
    credential?.vm.$emit('update:modelValue', 'c1')
    credential?.vm.$emit('update:modelValue', '__each_workspace__')
    expect(wrapper.emitted('credential')).toEqual([['c1'], ['']])
    expect(selects(mountEditor({ serviceId: '' }))[1]?.props('disabled')).toBe(true)
    expect(selects(mountEditor({ credentialId: 'c1' }))[1]?.props('modelValue')).toBe('c1')
  })

  it('edits key and required, which OAuth credentials cannot drop', async () => {
    const wrapper = mountEditor()
    await wrapper.get('input[aria-label="Key"]').setValue('gh_token')
    await wrapper.get('[aria-label="Required: gh_token"]').trigger('click')
    expect(wrapper.props('modelValue')).toMatchObject({ reqKey: 'gh_token', required: false })
    const oauth = mountEditor({ credentialType: 'mcp_oauth' })
    expect(oauth.get('[aria-label="Required: token"]').attributes('disabled')).toBeDefined()
  })

  it('shows its errors and removes the requirement', async () => {
    const wrapper = mountEditor({}, ['Pick a service'])
    expect(wrapper.get('ul').text()).toBe('Pick a service')
    await wrapper.get('[aria-label="Remove token"]').trigger('click')
    expect(wrapper.emitted('remove')).toHaveLength(1)
  })
})
