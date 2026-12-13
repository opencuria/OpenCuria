import { defineComponent, nextTick } from 'vue'
import { mount } from '@vue/test-utils'
import { afterEach, assert, describe, expect, it } from 'vitest'

import { Sheet, SheetContent } from './index'
import SheetDescription from './SheetDescription.vue'
import SheetTitle from './SheetTitle.vue'

const SheetHarness = defineComponent({
  components: { SheetRoot: Sheet, SheetContent, SheetDescription, SheetTitle },
  props: { showCloseButton: { type: Boolean, default: true } },
  template: `
    <SheetRoot :open="true">
      <SheetContent side="left" :show-close-button="showCloseButton">
        <SheetTitle>Navigation</SheetTitle>
        <SheetDescription>Workspace links.</SheetDescription>
      </SheetContent>
    </SheetRoot>
  `,
})

describe('SheetContent', () => {
  afterEach(() => {
    document.body.innerHTML = ''
  })

  it('names its overlay, content and close button as sheet parts', async () => {
    mount(SheetHarness, { attachTo: document.body })
    await nextTick()

    const content = document.body.querySelector('[data-slot="sheet-content"]')
    assert.exists(content)
    expect(content.getAttribute('data-side')).toBe('left')
    expect(content.textContent).toContain('Navigation')
    expect(document.body.querySelector('[data-slot="sheet-overlay"]')).not.toBeNull()
    expect(document.body.querySelector('[data-slot="dialog-overlay"]')).toBeNull()
    const close = content.querySelector('[data-slot="sheet-close"]')
    assert.exists(close)
    expect(close.textContent).toContain('Close')
  })

  it('leaves the close button out on request', async () => {
    mount(SheetHarness, { attachTo: document.body, props: { showCloseButton: false } })
    await nextTick()

    expect(document.body.querySelector('[data-slot="sheet-content"]')).not.toBeNull()
    expect(document.body.querySelector('[data-slot="sheet-close"]')).toBeNull()
  })
})
