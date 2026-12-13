import { afterEach, describe, expect, it } from 'vitest'
import { defineComponent, nextTick } from 'vue'
import { mount } from '@vue/test-utils'

import { Dialog, DialogContent, DialogDescription, DialogTitle } from './index'
import DialogFooter from './DialogFooter.vue'

const Harness = defineComponent({
  components: { DialogRoot: Dialog, DialogContent, DialogDescription, DialogTitle, DialogFooter },
  props: { showCloseButton: { type: Boolean, default: false } },
  data: () => ({ open: true }),
  template: `
    <DialogRoot v-model:open="open">
      <DialogContent :show-close-button="false">
        <DialogTitle>Rename</DialogTitle>
        <DialogDescription>Pick a name.</DialogDescription>
        <DialogFooter class="pt-2" :show-close-button="showCloseButton"><button>Save</button></DialogFooter>
      </DialogContent>
    </DialogRoot>
  `,
})

function footer(): HTMLElement | null {
  return document.querySelector('[data-slot="dialog-footer"]')
}

afterEach(() => {
  document.body.innerHTML = ''
})

describe('DialogFooter', () => {
  it('lays out the actions it is given', async () => {
    mount(Harness, { attachTo: document.body })
    await nextTick()
    expect(footer()?.className).toContain('pt-2')
    expect(footer()?.textContent.trim()).toBe('Save')
  })

  it('adds a Close button that closes the dialog on request', async () => {
    const wrapper = mount(Harness, { props: { showCloseButton: true }, attachTo: document.body })
    await nextTick()
    const close = [...(footer()?.querySelectorAll('button') ?? [])].find(
      (button) => button.textContent.trim() === 'Close',
    )
    close?.click()
    await nextTick()
    expect(wrapper.vm.open).toBe(false)
  })
})
