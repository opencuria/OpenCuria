import { afterEach, describe, expect, it } from 'vitest'
import { enableAutoUnmount } from '@vue/test-utils'
import { SelectContent as RekaSelectContent } from 'reka-ui'

import { mountInDocument } from '../forwarding.fixtures'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from './index'

enableAutoUnmount(afterEach)

describe('SelectContent', () => {
  it('positions as asked and passes undeclared reka-ui props through', async () => {
    const wrapper = await mountInDocument(
      { Select, SelectContent, SelectItem, SelectTrigger, SelectValue },
      `<Select :open="true" model-value="ubuntu">
        <SelectTrigger><SelectValue /></SelectTrigger>
        <SelectContent position="popper" :side-offset="2" :body-lock="false">
          <SelectItem value="ubuntu">Ubuntu</SelectItem>
        </SelectContent>
      </Select>`,
    )

    expect(wrapper.findComponent(RekaSelectContent).props()).toMatchObject({
      position: 'popper',
      align: 'center',
      sideOffset: 2,
      bodyLock: false,
    })
  })
})
