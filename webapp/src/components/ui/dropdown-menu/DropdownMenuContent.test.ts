import { afterEach, describe, expect, it } from 'vitest'
import { enableAutoUnmount } from '@vue/test-utils'
import { DropdownMenuContent as RekaDropdownMenuContent } from 'reka-ui'

import { mountInDocument } from '../forwarding.fixtures'
import DropdownMenu from './DropdownMenu.vue'
import DropdownMenuContent from './DropdownMenuContent.vue'
import DropdownMenuItem from './DropdownMenuItem.vue'
import DropdownMenuTrigger from './DropdownMenuTrigger.vue'

enableAutoUnmount(afterEach)

const components = { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger }

describe('DropdownMenuContent', () => {
  it('portals above the desktop overlay z-index', async () => {
    await mountInDocument(
      components,
      `<DropdownMenu :open="true">
        <DropdownMenuTrigger>Open</DropdownMenuTrigger>
        <DropdownMenuContent>
          <DropdownMenuItem>Choice</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>`,
    )

    const content = document.querySelector('[data-slot="dropdown-menu-content"]')
    expect(content).toBeTruthy()
    expect(content?.className).toContain('z-(--z-floating)')
  })

  it('starts at the wrapper defaults and passes undeclared reka-ui props through', async () => {
    const wrapper = await mountInDocument(
      components,
      `<DropdownMenu :open="true">
        <DropdownMenuTrigger>Workspace</DropdownMenuTrigger>
        <DropdownMenuContent side="top" :loop="true">
          <DropdownMenuItem>Rename</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>`,
    )

    expect(wrapper.findComponent(RekaDropdownMenuContent).props()).toMatchObject({
      side: 'top',
      align: 'start',
      sideOffset: 4,
      loop: true,
    })
  })
})
