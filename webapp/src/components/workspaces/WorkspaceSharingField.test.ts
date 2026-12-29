import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import WorkspaceSharingField from './WorkspaceSharingField.vue'

const stubs = {
  Select: {
    props: ['modelValue', 'disabled'],
    emits: ['update:modelValue'],
    template:
      '<select data-testid="sharing" :value="modelValue" :disabled="disabled" @change="$emit(\'update:modelValue\', $event.target.value)"><slot /></select>',
  },
  SelectTrigger: { template: '<div><slot /></div>' },
  SelectValue: { template: '<span />' },
  SelectContent: { template: '<slot />' },
  SelectItem: { props: ['value'], template: '<option :value="value"><slot /></option>' },
}

function mountField(modelValue: 'private' | 'previews' | 'use' | 'manage', disabled = false) {
  return mount(WorkspaceSharingField, { props: { modelValue, disabled }, global: { stubs } })
}

function hint(wrapper: ReturnType<typeof mountField>): string {
  return wrapper.get('[data-testid="edit-workspace-sharing-hint"]').text()
}

describe('WorkspaceSharingField', () => {
  it('offers every level in order and explains the chosen one', () => {
    const wrapper = mountField('previews')
    expect(wrapper.findAll('option').map((option) => option.text())).toEqual([
      'Private',
      'Previews',
      'Chats and tools',
      'Full access',
    ])
    expect(hint(wrapper)).toBe('Members can open its web previews.')
  })

  it.each(['use', 'manage'] as const)(
    'warns that members sharing it for %s work with its credentials',
    (sharing) => {
      expect(hint(mountField(sharing))).toContain('They work with its credentials and plugins.')
    },
  )

  it('locks the choice while the form is busy', () => {
    expect(
      mountField('private', true).get('[data-testid="sharing"]').attributes('disabled'),
    ).toBeDefined()
  })

  it('reports a chosen level and ignores unknown values', async () => {
    const wrapper = mountField('private')
    const select = wrapper.get('[data-testid="sharing"]')
    await select.setValue('manage')
    const unknown = document.createElement('option')
    unknown.value = 'everyone'
    select.element.append(unknown)
    await select.setValue('everyone')
    expect(wrapper.emitted('update:modelValue')).toEqual([['manage']])
  })
})
