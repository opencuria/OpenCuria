import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import type { Member } from '@opencuria/client/types/account'
import { dropdownMenuStubs, selectStubs } from '@/components/ui/stubs.fixtures'
import MemberRow from './MemberRow.vue'

const MEMBER: Member = {
  user_id: 2,
  email: 'bob@example.com',
  first_name: 'Bob',
  last_name: 'Builder',
  role: 'member',
  is_active: true,
  has_password: true,
  joined_at: '2026-12-01T00:00:00Z',
}

const stubs = {
  ...dropdownMenuStubs,
  ...selectStubs,
  DropdownMenuItem: {
    emits: ['select'],
    template: '<button type="button" v-bind="$attrs" @click="$emit(\'select\')"><slot /></button>',
  },
}

function mountRow(overrides: Partial<Member> = {}, self = false) {
  return mount(MemberRow, {
    props: { member: { ...MEMBER, ...overrides }, self, busy: false },
    global: { stubs },
  })
}

describe('MemberRow', () => {
  it('names the member and offers role, reset link and removal', async () => {
    const wrapper = mountRow()

    expect(wrapper.text()).toContain('Bob Builder')
    expect(wrapper.text()).toContain('bob@example.com')
    await wrapper.get('[data-testid="member-reset-link-2"]').trigger('click')
    await wrapper.get('[data-testid="member-remove-2"]').trigger('click')
    expect(wrapper.emitted('resetLink')).toHaveLength(1)
    expect(wrapper.emitted('remove')).toHaveLength(1)
  })

  it('reports only a different, known role', () => {
    const wrapper = mountRow()
    const select = wrapper.findComponent({ name: 'Select' })

    select.vm.$emit('update:modelValue', 'member')
    select.vm.$emit('update:modelValue', 'owner')
    select.vm.$emit('update:modelValue', 'admin')

    expect(wrapper.emitted('role')).toEqual([['admin']])
  })

  it('shows the own membership without controls', () => {
    const wrapper = mountRow({ role: 'admin' }, true)

    expect(wrapper.text()).toContain('You')
    expect(wrapper.text()).toContain('Admin')
    expect(wrapper.findComponent({ name: 'Select' }).exists()).toBe(false)
    expect(wrapper.find('[data-testid="member-actions-2"]').exists()).toBe(false)
  })

  it('names members by address and offers no reset link without a usable password', () => {
    const sso = mountRow({ first_name: '', last_name: '', has_password: false })
    expect(sso.text()).toContain('bob@example.com')
    expect(sso.find('[data-testid="member-reset-link-2"]').exists()).toBe(false)

    const disabled = mountRow({ is_active: false })
    expect(disabled.text()).toContain('Deactivated')
    expect(disabled.find('[data-testid="member-reset-link-2"]').exists()).toBe(false)
    expect(disabled.find('[data-testid="member-remove-2"]').exists()).toBe(true)
  })
})
