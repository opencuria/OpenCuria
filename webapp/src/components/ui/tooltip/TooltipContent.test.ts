import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount } from '@vue/test-utils'
import { TooltipContent as RekaTooltipContent } from 'reka-ui'

import { mountInDocument } from '../forwarding.fixtures'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from './index'

enableAutoUnmount(afterEach)

/** jsdom has no ResizeObserver; the tooltip arrow measures itself with one. */
class SilentResizeObserver implements ResizeObserver {
  observe = (): undefined => undefined
  unobserve = (): undefined => undefined
  disconnect = (): undefined => undefined
}

beforeEach(() => {
  vi.stubGlobal('ResizeObserver', SilentResizeObserver)
})
afterEach(() => {
  vi.unstubAllGlobals()
})

describe('TooltipContent', () => {
  it('keeps the side offset default and passes undeclared reka-ui props through', async () => {
    const wrapper = await mountInDocument(
      { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger },
      `<TooltipProvider>
        <Tooltip :open="true">
          <TooltipTrigger>Info</TooltipTrigger>
          <TooltipContent side="right" aria-label="Help text" :hide-when-detached="true">
            Hint
          </TooltipContent>
        </Tooltip>
      </TooltipProvider>`,
    )

    expect(wrapper.findComponent(RekaTooltipContent).props()).toMatchObject({
      side: 'right',
      sideOffset: 0,
      ariaLabel: 'Help text',
      hideWhenDetached: true,
    })
  })
})
