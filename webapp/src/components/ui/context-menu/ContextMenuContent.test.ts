import { afterEach, describe, expect, it } from 'vitest'
import { enableAutoUnmount } from '@vue/test-utils'
import { ContextMenuContent as RekaContextMenuContent } from 'reka-ui'

import { mountInDocument } from '../forwarding.fixtures'
import { ContextMenu, ContextMenuContent, ContextMenuItem, ContextMenuTrigger } from './index'

enableAutoUnmount(afterEach)

describe('ContextMenuContent', () => {
  it('opens on a context click with its declared and undeclared reka-ui props', async () => {
    const wrapper = await mountInDocument(
      { ContextMenu, ContextMenuContent, ContextMenuItem, ContextMenuTrigger },
      `<ContextMenu>
        <ContextMenuTrigger>Commit</ContextMenuTrigger>
        <ContextMenuContent :collision-padding="12" :loop="true">
          <ContextMenuItem>Copy</ContextMenuItem>
        </ContextMenuContent>
      </ContextMenu>`,
    )
    await wrapper.get('[data-slot="context-menu-trigger"]').trigger('contextmenu')

    expect(wrapper.findComponent(RekaContextMenuContent).props()).toMatchObject({
      collisionPadding: 12,
      loop: true,
    })
  })
})
