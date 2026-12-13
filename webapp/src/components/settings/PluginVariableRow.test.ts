import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { emptyVariableRow, type VariableRow } from '@opencuria/chat-core/pluginForms'

import { dropdownMenuStubs } from '@/components/ui/stubs.fixtures'
import PluginVariableRow from './PluginVariableRow.vue'

const CREDENTIALS = [
  { id: 'c1', name: 'GitHub token', service_id: 'svc-gh', service_name: 'GitHub' },
  { id: 'c2', name: 'Backup token', service_id: 'svc-gh', service_name: 'GitHub' },
]

const stubs = {
  ...dropdownMenuStubs,
  DropdownMenuItem: {
    emits: ['select'],
    template: '<button type="button" class="item" @click="$emit(\'select\')"><slot /></button>',
  },
}

function mountRow(overrides: Partial<VariableRow> = {}) {
  const wrapper = mount(PluginVariableRow, {
    props: {
      label: 'Variable',
      index: 0,
      credentials: CREDENTIALS,
      modelValue: { ...emptyVariableRow(), ...overrides },
      'onUpdate:modelValue': (value: VariableRow) => wrapper.setProps({ modelValue: value }),
    },
    global: { stubs },
  })
  return wrapper
}

function row(wrapper: ReturnType<typeof mountRow>): VariableRow {
  return wrapper.props('modelValue')
}

function item(wrapper: ReturnType<typeof mountRow>, text: string) {
  const found = wrapper.findAll('.item').find((candidate) => candidate.text().startsWith(text))
  if (!found) throw new Error(`no item ${text}`)
  return found
}

describe('PluginVariableRow', () => {
  it('edits a plain variable and suggests secrecy for secret-looking names once', async () => {
    const wrapper = mountRow()
    await wrapper.get('[aria-label="Variable 1 name"]').setValue('GITHUB_TOKEN')
    expect(row(wrapper).secret).toBe(true)
    await wrapper.get('[aria-label="GITHUB_TOKEN is secret"]').trigger('click')
    expect(row(wrapper).secret).toBe(false)
    await wrapper.get('[aria-label="Variable 1 name"]').setValue('GITHUB_TOKEN_2')
    expect(row(wrapper).secret).toBe(false)
    await wrapper.get('[aria-label="Variable 1 value"]').setValue('plain')
    expect(row(wrapper).value).toBe('plain')
  })

  it('takes a secret from a value, each workspace or an existing credential', async () => {
    const wrapper = mountRow({ key: 'API_KEY', secret: true })
    await wrapper.get('[aria-label="Variable 1 secret value"]').setValue('sk-1')
    expect(row(wrapper).value).toBe('sk-1')
    await item(wrapper, 'Each workspace adds its own').trigger('click')
    expect(row(wrapper)).toMatchObject({ source: 'per_user', value: '' })
    expect(wrapper.get('[data-testid="plugin-variable-source-0"]').text()).toBe(
      'Each workspace adds its own',
    )
    await item(wrapper, 'GitHub token').trigger('click')
    expect(row(wrapper)).toMatchObject({
      source: 'credential',
      credentialId: 'c1',
      credentialName: 'GitHub token',
      serviceId: 'svc-gh',
    })
    expect(wrapper.get('[data-testid="plugin-variable-source-0"]').text()).toBe('GitHub token')
  })

  it('keeps a saved secret and offers only the other credentials', () => {
    const wrapper = mountRow({
      key: 'API_KEY',
      secret: true,
      credentialId: 'c1',
      credentialName: 'GitHub token',
    })
    expect(wrapper.get('[aria-label="Variable 1 secret value"]').attributes('placeholder')).toBe(
      'Saved · GitHub token',
    )
    expect(wrapper.text()).toContain('Keep the saved value or enter a new one')
    expect(wrapper.findAll('.item').map((entry) => entry.text())).not.toContain(
      'GitHub tokenGitHub',
    )
    expect(wrapper.text()).toContain('Backup token')
  })

  it('clears everything secret when made plain again and removes the row', async () => {
    const wrapper = mountRow({
      key: 'API_KEY',
      secret: true,
      source: 'credential',
      credentialId: 'c1',
      credentialName: 'GitHub token',
      serviceId: 'svc-gh',
      requirementKey: 'api_key',
    })
    await wrapper.get('[aria-label="API_KEY is secret"]').trigger('click')
    expect(row(wrapper)).toMatchObject({
      secret: false,
      source: 'value',
      value: '',
      credentialId: '',
      credentialName: '',
      serviceId: '',
      requirementKey: '',
    })
    await wrapper.get('[aria-label="Remove API_KEY"]').trigger('click')
    expect(wrapper.emitted('remove')).toHaveLength(1)
    expect(mountRow().find('[aria-label="Make variable 1 secret"]').exists()).toBe(true)
  })
})
