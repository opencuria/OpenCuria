import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import ConfirmDialog from './ConfirmDialog.vue'
import { dialogStubs } from '@/components/ui/stubs.fixtures'

function mountDialog() {
  return mount(ConfirmDialog, {
    props: {
      open: true,
      title: 'Remove workspace?',
      description: 'This cannot be undone.',
      confirmLabel: 'Remove',
      testId: 'remove-workspace',
    },
    global: { stubs: dialogStubs },
  })
}

describe('ConfirmDialog', () => {
  it('confirms and closes from the confirm button only', async () => {
    const wrapper = mountDialog()
    expect(wrapper.get('[data-testid="remove-workspace-dialog"]').text()).toContain(
      'This cannot be undone.',
    )
    await wrapper.get('[data-testid="remove-workspace-confirm"]').trigger('click')
    expect(wrapper.emitted('confirm')).toHaveLength(1)
    expect(wrapper.emitted('update:open')).toEqual([[false]])
  })

  it('closes without confirming on cancel', async () => {
    const wrapper = mountDialog()
    await wrapper.get('button').trigger('click')
    expect(wrapper.emitted('confirm')).toBeUndefined()
    expect(wrapper.emitted('update:open')).toEqual([[false]])
  })
})
