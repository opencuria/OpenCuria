import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import ProviderAccountConfirm from './ProviderAccountConfirm.vue'

describe('ProviderAccountConfirm', () => {
  it('warns what deleting or unsharing interrupts', () => {
    expect(
      mount(ProviderAccountConfirm, { props: { action: 'delete', saving: false } }).text(),
    ).toContain('Deleting this account immediately interrupts')
    expect(
      mount(ProviderAccountConfirm, { props: { action: 'unshare', saving: false } }).text(),
    ).toContain('Unsharing transfers this account to you')
  })

  it('confirms or cancels, and cannot confirm twice while saving', async () => {
    const wrapper = mount(ProviderAccountConfirm, { props: { action: 'delete', saving: false } })
    await wrapper.get('[data-testid="confirm-account-action"]').trigger('click')
    await wrapper
      .findAll('button')
      .find((button) => button.text() === 'Cancel')
      ?.trigger('click')
    expect(wrapper.emitted('confirm')).toHaveLength(1)
    expect(wrapper.emitted('cancel')).toHaveLength(1)
    await wrapper.setProps({ saving: true })
    expect(
      wrapper.get('[data-testid="confirm-account-action"]').attributes('disabled'),
    ).toBeDefined()
  })
})
