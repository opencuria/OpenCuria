import { afterEach, describe, expect, it } from 'vitest'
import { enableAutoUnmount } from '@vue/test-utils'
import { PopoverContent as RekaPopoverContent } from 'reka-ui'

import { mountInDocument } from '../forwarding.fixtures'
import { Popover, PopoverContent, PopoverTrigger } from './index'

enableAutoUnmount(afterEach)

describe('PopoverContent', () => {
  it('forwards its declared props and passes other reka-ui props through', async () => {
    const wrapper = await mountInDocument(
      { Popover, PopoverContent, PopoverTrigger },
      `<Popover :open="true">
        <PopoverTrigger>Open</PopoverTrigger>
        <PopoverContent side="top" :avoid-collisions="false" position-strategy="absolute">
          Panel
        </PopoverContent>
      </Popover>`,
    )

    expect(wrapper.findComponent(RekaPopoverContent).props()).toMatchObject({
      side: 'top',
      align: 'center',
      sideOffset: 4,
      avoidCollisions: false,
      positionStrategy: 'absolute',
    })
  })

  it('ends at the window and scrolls what does not fit', async () => {
    await mountInDocument(
      { Popover, PopoverContent, PopoverTrigger },
      `<Popover :open="true">
        <PopoverTrigger>Open</PopoverTrigger>
        <PopoverContent>Panel</PopoverContent>
      </Popover>`,
    )

    const content = document.querySelector('[data-slot="popover-content"]')
    expect(content?.classList).toContain('max-h-(--reka-popover-content-available-height)')
    expect(content?.classList).toContain('overflow-y-auto')
  })
})
