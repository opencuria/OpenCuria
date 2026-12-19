import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import type { Invitation } from '@opencuria/client/types/account'
import InvitationRow from './InvitationRow.vue'

const INVITATION: Invitation = {
  id: 'inv-1',
  email: 'pat@example.com',
  role: 'member',
  invited_by: 'Ada',
  created_at: '2026-12-10T00:00:00Z',
  expires_at: '2026-12-17T00:00:00Z',
  expired: false,
}

function mountRow(overrides: Partial<Invitation> = {}, emailEnabled = false, busy = false) {
  return mount(InvitationRow, {
    props: { invitation: { ...INVITATION, ...overrides }, busy, emailEnabled },
  })
}

describe('InvitationRow', () => {
  it('shows the address, role, inviter and expiry of an open invitation', () => {
    const wrapper = mountRow()

    expect(wrapper.text()).toContain('pat@example.com')
    expect(wrapper.text()).toMatch(/Member · invited by Ada · until \S/)
    expect(wrapper.text()).not.toContain('Expired')
    expect(wrapper.get('[data-testid="invitation-resend-inv-1"]').text()).toBe('New link')
  })

  it('marks expired invitations and offers resending by email', () => {
    const wrapper = mountRow({ role: 'admin', expired: true, invited_by: '' }, true)

    expect(wrapper.text()).toContain('Expired')
    expect(wrapper.text()).toContain('Admin')
    expect(wrapper.text()).not.toContain('invited by')
    expect(wrapper.text()).not.toContain('until')
    expect(wrapper.get('[data-testid="invitation-resend-inv-1"]').text()).toBe('Resend')
  })

  it('asks for a new link or the revocation, unless busy', async () => {
    const wrapper = mountRow()
    await wrapper.get('[data-testid="invitation-resend-inv-1"]').trigger('click')
    await wrapper.get('[data-testid="invitation-revoke-inv-1"]').trigger('click')
    expect(wrapper.emitted('resend')).toHaveLength(1)
    expect(wrapper.emitted('revoke')).toHaveLength(1)

    const busy = mountRow({}, false, true)
    expect(busy.get('[data-testid="invitation-resend-inv-1"]').attributes('disabled')).toBeDefined()
    expect(busy.get('[data-testid="invitation-revoke-inv-1"]').attributes('disabled')).toBeDefined()
  })
})
