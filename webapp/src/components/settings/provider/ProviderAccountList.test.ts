import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import type { ProviderAccount } from '@opencuria/chat-core/providerAccounts'
import { buildProviderAccount } from '@opencuria/chat-core/providerAccounts.fixtures'

import ProviderAccountList from './ProviderAccountList.vue'

function mountList(accounts: ProviderAccount[], saving = false) {
  return mount(ProviderAccountList, { props: { accounts, saving } })
}

function button(wrapper: ReturnType<typeof mountList>, text: string) {
  return wrapper.findAll('button').filter((candidate) => candidate.text() === text)
}

describe('ProviderAccountList', () => {
  it('marks the active account and switches to another one', async () => {
    const active = buildProviderAccount({
      id: 'a',
      label: 'Work',
      is_active: true,
      connected: true,
    })
    const other = buildProviderAccount({
      id: 'b',
      is_active: false,
      label: 'Shared',
      scope: 'organization',
      connected: true,
      can_manage: false,
    })
    const wrapper = mountList([active, other])
    expect(wrapper.text()).toContain('Active')
    expect(wrapper.text()).toContain('Organization shared')
    await button(wrapper, 'Use')[0]?.trigger('click')
    await wrapper.get('[data-testid="select-no-account"]').trigger('click')
    expect(wrapper.emitted('use')).toEqual([['b'], [null]])
    expect(wrapper.find('[data-testid="edit-account-b"]').exists()).toBe(false)
  })

  it('cannot use a disconnected account and edits manageable ones', async () => {
    const account = buildProviderAccount({ id: 'c', is_active: false, connected: false })
    const wrapper = mountList([account])
    expect(wrapper.text()).toContain('Not connected')
    expect(button(wrapper, 'Use')[0]?.attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-testid="select-no-account"]').attributes('disabled')).toBeDefined()
    await wrapper.get('[data-testid="edit-account-c"]').trigger('click')
    expect(wrapper.emitted('edit')).toEqual([[account]])
  })

  it('starts empty with only Add account and locks it while saving', async () => {
    const wrapper = mountList([])
    expect(wrapper.text()).toContain('No accounts yet.')
    expect(wrapper.find('[data-testid="select-no-account"]').exists()).toBe(false)
    await wrapper.get('[data-testid="add-provider-account"]').trigger('click')
    expect(wrapper.emitted('add')).toHaveLength(1)
    expect(
      mountList([], true).get('[data-testid="add-provider-account"]').attributes('disabled'),
    ).toBeDefined()
  })
})
