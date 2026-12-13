import { afterEach, describe, expect, it } from 'vitest'
import { enableAutoUnmount } from '@vue/test-utils'
import { DropdownMenuSubContent as RekaDropdownMenuSubContent } from 'reka-ui'

import { mountInDocument } from '../forwarding.fixtures'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from './index'

enableAutoUnmount(afterEach)

describe('DropdownMenuSubContent', () => {
  it('hands the side offset and undeclared reka-ui props to the submenu part', async () => {
    const wrapper = await mountInDocument(
      {
        DropdownMenu,
        DropdownMenuContent,
        DropdownMenuItem,
        DropdownMenuSub,
        DropdownMenuSubContent,
        DropdownMenuSubTrigger,
        DropdownMenuTrigger,
      },
      `<DropdownMenu :open="true">
        <DropdownMenuTrigger>Models</DropdownMenuTrigger>
        <DropdownMenuContent>
          <DropdownMenuSub :open="true">
            <DropdownMenuSubTrigger>More</DropdownMenuSubTrigger>
            <DropdownMenuSubContent :side-offset="6" :loop="true">
              <DropdownMenuItem>Other</DropdownMenuItem>
            </DropdownMenuSubContent>
          </DropdownMenuSub>
        </DropdownMenuContent>
      </DropdownMenu>`,
    )

    expect(wrapper.findComponent(RekaDropdownMenuSubContent).props()).toMatchObject({
      sideOffset: 6,
      loop: true,
    })
  })
})
