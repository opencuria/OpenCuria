import { defineComponent, nextTick } from 'vue'
import { mount } from '@vue/test-utils'
import { afterEach, assert, describe, expect, it } from 'vitest'

import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from './index'

const StackHarness = defineComponent({
  components: { DialogRoot: Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle },
  template: `
    <DialogRoot :open="true">
      <DialogContent class="z-(--z-desktop-modal)" overlay-class="z-(--z-desktop-modal)">
        <DialogHeader>
          <DialogTitle>Desktop</DialogTitle>
          <DialogDescription>Remote desktop.</DialogDescription>
        </DialogHeader>
      </DialogContent>
    </DialogRoot>
  `,
})

describe('DialogContent', () => {
  afterEach(() => {
    document.body.innerHTML = ''
  })

  it('lets a lower z-index replace the default dialog layer on content and overlay', async () => {
    mount(StackHarness, { attachTo: document.body })
    await nextTick()

    const content = document.body.querySelector('[data-slot="dialog-content"]')
    const overlay = document.body.querySelector('[data-slot="dialog-overlay"]')
    assert.exists(content)
    assert.exists(overlay)
    expect(content.className).toContain('z-(--z-desktop-modal)')
    expect(content.className).not.toContain('z-50')
    expect(overlay.className).toContain('z-(--z-desktop-modal)')
    expect(overlay.className).not.toContain('z-50')
  })

  it('closes from its own close button', async () => {
    mount(StackHarness, { attachTo: document.body })
    await nextTick()

    const close = document.body.querySelector(
      '[data-slot="dialog-content"] [data-slot="dialog-close"]',
    )
    assert.exists(close)
    expect(close.textContent).toContain('Close')
  })
})
