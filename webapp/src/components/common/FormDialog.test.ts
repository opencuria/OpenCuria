import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import { dialogStubs } from '@/components/ui/stubs.fixtures'
import FormDialog from './FormDialog.vue'

const DialogStub = {
  props: ['open'],
  emits: ['update:open'],
  template: '<div><slot /></div>',
}

function mountDialog(props: { saving?: boolean; canSubmit?: boolean; error?: string } = {}) {
  return mount(FormDialog, {
    props: {
      open: true,
      title: 'Rename',
      description: 'Pick a name.',
      formId: 'rename-form',
      saving: false,
      canSubmit: true,
      submitLabel: 'Save',
      testId: 'rename',
      ...props,
    },
    slots: { default: '<input name="name" />' },
    global: { stubs: { ...dialogStubs, Dialog: DialogStub } },
  })
}

describe('FormDialog', () => {
  it('submits the form and closes on cancel', async () => {
    const wrapper = mountDialog()
    const submit = wrapper.get('[data-testid="rename-submit"]')
    expect(submit.attributes('form')).toBe('rename-form')
    expect(submit.text()).toBe('Save')
    await wrapper.get('form#rename-form').trigger('submit')
    expect(wrapper.emitted('submit')).toHaveLength(1)
    await wrapper
      .findAll('button')
      .find((button) => button.text() === 'Cancel')
      ?.trigger('click')
    expect(wrapper.emitted('update:open')).toEqual([[false]])
  })

  it('shows the server error and blocks an incomplete form', () => {
    const wrapper = mountDialog({ canSubmit: false, error: 'Name taken' })
    expect(wrapper.get('[role="alert"]').text()).toBe('Name taken')
    expect(wrapper.get('[data-testid="rename-submit"]').attributes('disabled')).toBeDefined()
    expect(mountDialog().find('[role="alert"]').exists()).toBe(false)
  })

  it('locks the fields and stays open while saving', async () => {
    const wrapper = mountDialog({ saving: true })
    expect(wrapper.get('fieldset').attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-testid="rename-submit"]').text()).toBe('Saving…')
    wrapper.getComponent(DialogStub).vm.$emit('update:open', false)
    expect(wrapper.emitted('update:open')).toBeUndefined()
    await wrapper.setProps({ saving: false })
    wrapper.getComponent(DialogStub).vm.$emit('update:open', false)
    expect(wrapper.emitted('update:open')).toEqual([[false]])
  })
})
