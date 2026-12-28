import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import type { Invitation, IssuedInvitation, Member } from '@opencuria/client/types/account'
import { documentElement } from '@/components/queries.fixtures'
import { dropdownMenuStubs, selectStubs } from '@/components/ui/stubs.fixtures'
import { getAuthProviders } from '@/services/auth.api'
import {
  changeMemberRole,
  createPasswordResetLink,
  inviteMember,
  listInvitations,
  listMembers,
  removeMember,
  resendInvitation,
  revokeInvitation,
} from '@/services/organizations.api'
import { useAuthStore } from '@/stores/auth'
import MembersPanel from './MembersPanel.vue'

vi.mock('@/services/auth.api', () => ({ getAuthProviders: vi.fn() }))
vi.mock('@/services/organizations.api', () => ({
  listMembers: vi.fn(),
  listInvitations: vi.fn(),
  changeMemberRole: vi.fn(),
  removeMember: vi.fn(),
  createPasswordResetLink: vi.fn(),
  inviteMember: vi.fn(),
  resendInvitation: vi.fn(),
  revokeInvitation: vi.fn(),
}))
const toast = vi.hoisted(() => ({ error: vi.fn() }))
vi.mock('vue-sonner', () => ({ toast }))
enableAutoUnmount(afterEach)

const ORG = 'org-1'

function member(userId: number, overrides: Partial<Member> = {}): Member {
  return {
    user_id: userId,
    email: `user${String(userId)}@example.com`,
    first_name: `User${String(userId)}`,
    last_name: '',
    role: 'member',
    is_active: true,
    has_password: true,
    joined_at: '2026-12-01T00:00:00Z',
    ...overrides,
  }
}

const PENDING: Invitation = {
  id: 'inv-1',
  email: 'pat@example.com',
  role: 'admin',
  invited_by: 'Ada',
  created_at: '2026-12-10T00:00:00Z',
  expires_at: '2026-12-17T00:00:00Z',
  expired: false,
}

function issued(overrides: Partial<IssuedInvitation> = {}): IssuedInvitation {
  return { ...PENDING, url: 'https://oc.test/invite/abc', email_sent: false, ...overrides }
}

const stubs = {
  ...dropdownMenuStubs,
  ...selectStubs,
  DropdownMenuItem: {
    emits: ['select'],
    template: '<button type="button" v-bind="$attrs" @click="$emit(\'select\')"><slot /></button>',
  },
}

async function mountPanel() {
  const wrapper = mount(MembersPanel, { attachTo: document.body, global: { stubs } })
  await flushPromises()
  return wrapper
}

function setInput(selector: string, value: string): void {
  const input = documentElement(selector)
  if (!(input instanceof HTMLInputElement)) throw new Error(`${selector} is not an input`)
  input.value = value
  input.dispatchEvent(new Event('input'))
}

describe('MembersPanel', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    const auth = useAuthStore()
    auth.activeOrganizationId = ORG
    auth.user = {
      id: 1,
      email: 'user1@example.com',
      first_name: 'User1',
      last_name: '',
      is_instance_admin: false,
      has_password: true,
    }
    vi.mocked(getAuthProviders).mockResolvedValue({
      password_enabled: true,
      email_enabled: false,
      sso: {
        enabled: false,
        provider: null,
        authorization_endpoint: null,
        client_id: null,
        scope: null,
      },
    })
    vi.mocked(listMembers).mockResolvedValue([
      member(1, { role: 'admin' }),
      member(2),
      member(3, { has_password: false, first_name: '', email: 'sso@example.com' }),
      member(4, { is_active: false }),
    ])
    vi.mocked(listInvitations).mockResolvedValue([PENDING])
  })

  it('lists members with their roles, the admin itself without controls', async () => {
    const wrapper = await mountPanel()

    expect(listMembers).toHaveBeenCalledWith(ORG)
    const self = wrapper.get('[data-testid="member-1"]')
    expect(self.text()).toContain('You')
    expect(self.text()).toContain('Admin')
    expect(self.find('[data-testid="member-actions-1"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="member-3"]').text()).toContain('sso@example.com')
    expect(wrapper.get('[data-testid="member-4"]').text()).toContain('Deactivated')
    expect(wrapper.find('[data-testid="member-reset-link-2"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="member-reset-link-3"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="member-reset-link-4"]').exists()).toBe(false)
    const invitation = wrapper.get('[data-testid="invitation-inv-1"]')
    expect(invitation.text()).toContain('pat@example.com')
    expect(invitation.text()).toContain('Admin · invited by Ada · until')
    expect(invitation.text()).toContain('New link')
  })

  it('changes another member’s role', async () => {
    vi.mocked(changeMemberRole).mockResolvedValue(member(2, { role: 'admin' }))
    const wrapper = await mountPanel()

    const select = wrapper.findAllComponents({ name: 'Select' })[0]
    select?.vm.$emit('update:modelValue', 'member')
    select?.vm.$emit('update:modelValue', 'nonsense')
    select?.vm.$emit('update:modelValue', 'admin')
    await flushPromises()

    expect(changeMemberRole).toHaveBeenCalledOnce()
    expect(changeMemberRole).toHaveBeenCalledWith(ORG, 2, 'admin')
    expect(wrapper.findAllComponents({ name: 'Select' })[0]?.props('modelValue')).toBe('admin')
  })

  it('removes a member only once confirmed', async () => {
    vi.mocked(removeMember).mockResolvedValue()
    const wrapper = await mountPanel()

    await wrapper.get('[data-testid="member-remove-2"]').trigger('click')
    await flushPromises()
    expect(documentElement('[data-testid="member-remove-dialog"]').textContent).toContain(
      'Remove User2?',
    )
    expect(removeMember).not.toHaveBeenCalled()
    documentElement('[data-testid="member-remove-confirm"]').click()
    await flushPromises()

    expect(removeMember).toHaveBeenCalledWith(ORG, 2)
    expect(wrapper.find('[data-testid="member-2"]').exists()).toBe(false)
  })

  it('shows a password reset link once', async () => {
    vi.mocked(createPasswordResetLink).mockResolvedValue({
      url: 'https://oc.test/reset-password/tok',
      expires_at: '2026-12-20T00:00:00Z',
    })
    const wrapper = await mountPanel()

    await wrapper.get('[data-testid="member-reset-link-2"]').trigger('click')
    await flushPromises()

    expect(createPasswordResetLink).toHaveBeenCalledWith(ORG, 2)
    expect(documentElement('[data-testid="member-link-dialog"]').textContent).toContain(
      'Password reset link for User2',
    )
    expect(documentElement('[data-testid="member-link-url"]').textContent.trim()).toBe(
      'https://oc.test/reset-password/tok',
    )
    documentElement('[data-testid="member-link-done"]').click()
    await flushPromises()
    expect(document.querySelector('[data-testid="member-link-dialog"]')).toBeNull()
  })

  it('invites an address and shows its link', async () => {
    vi.mocked(inviteMember).mockResolvedValue(
      issued({ id: 'inv-2', email: 'new@example.com', role: 'member', email_sent: true }),
    )
    const wrapper = await mountPanel()

    await wrapper.get('[data-testid="invite-member"]').trigger('click')
    await flushPromises()
    expect(documentElement('[data-testid="invite-member-dialog"]').textContent).toContain(
      'Copy the link and send it to them.',
    )
    setInput('[data-testid="invite-member-email"]', ' new@example.com ')
    await flushPromises()
    documentElement('[data-testid="invite-member-submit"]').click()
    await flushPromises()

    expect(inviteMember).toHaveBeenCalledWith(ORG, { email: 'new@example.com', role: 'member' })
    expect(documentElement('[data-testid="member-link-dialog"]').textContent).toContain(
      'Invitation sent to new@example.com',
    )
    const rows = wrapper.findAll('[data-testid^="invitation-inv-"]')
    expect(rows.map((row) => row.attributes('data-testid'))).toEqual([
      'invitation-inv-2',
      'invitation-inv-1',
    ])
  })

  it('keeps the invite dialog open with the server’s refusal', async () => {
    vi.mocked(inviteMember).mockRejectedValue(new Error('This person is a member already.'))
    const wrapper = await mountPanel()

    await wrapper.get('[data-testid="invite-member"]').trigger('click')
    await flushPromises()
    const roles = wrapper.findAllComponents({ name: 'Select' })
    roles[roles.length - 1]?.vm.$emit('update:modelValue', 'admin')
    setInput('[data-testid="invite-member-email"]', 'user2@example.com')
    await flushPromises()
    documentElement('[data-testid="invite-member-submit"]').click()
    await flushPromises()

    expect(inviteMember).toHaveBeenCalledWith(ORG, { email: 'user2@example.com', role: 'admin' })
    expect(documentElement('[data-testid="invite-member-dialog"]').textContent).toContain(
      'This person is a member already.',
    )
    expect(document.querySelector('[data-testid="member-link-dialog"]')).toBeNull()
  })

  it('renews an invitation and revokes one once confirmed', async () => {
    vi.mocked(resendInvitation).mockResolvedValue(issued({ url: 'https://oc.test/invite/new' }))
    vi.mocked(revokeInvitation).mockResolvedValue()
    const wrapper = await mountPanel()

    await wrapper.get('[data-testid="invitation-resend-inv-1"]').trigger('click')
    await flushPromises()
    expect(resendInvitation).toHaveBeenCalledWith(ORG, 'inv-1')
    expect(documentElement('[data-testid="member-link-url"]').textContent.trim()).toBe(
      'https://oc.test/invite/new',
    )
    documentElement('[data-testid="member-link-done"]').click()
    await flushPromises()

    await wrapper.get('[data-testid="invitation-revoke-inv-1"]').trigger('click')
    await flushPromises()
    documentElement('[data-testid="invitation-revoke-confirm"]').click()
    await flushPromises()
    expect(revokeInvitation).toHaveBeenCalledWith(ORG, 'inv-1')
    expect(wrapper.find('[data-testid="invitations-list"]').exists()).toBe(false)
  })

  it('offers resending by email when the instance sends email', async () => {
    vi.mocked(getAuthProviders).mockResolvedValue({
      password_enabled: true,
      email_enabled: true,
      sso: {
        enabled: false,
        provider: null,
        authorization_endpoint: null,
        client_id: null,
        scope: null,
      },
    })
    vi.mocked(listInvitations).mockResolvedValue([{ ...PENDING, expired: true, invited_by: '' }])
    const wrapper = await mountPanel()

    const row = wrapper.get('[data-testid="invitation-inv-1"]')
    expect(row.text()).toContain('Resend')
    expect(row.text()).toContain('Expired')
    expect(row.text()).not.toContain('invited by')
    await wrapper.get('[data-testid="invite-member"]').trigger('click')
    await flushPromises()
    expect(documentElement('[data-testid="invite-member-dialog"]').textContent).toContain(
      'They get an email with a link to join.',
    )
  })

  it('reports failed changes and failed loading', async () => {
    vi.mocked(changeMemberRole).mockRejectedValue(new Error('Another admin has to change it.'))
    const wrapper = await mountPanel()
    wrapper.findAllComponents({ name: 'Select' })[0]?.vm.$emit('update:modelValue', 'admin')
    await flushPromises()
    expect(toast.error).toHaveBeenCalledWith('Failed to change the role', {
      description: 'Another admin has to change it.',
      duration: 8000,
    })

    vi.mocked(listMembers).mockRejectedValueOnce(new Error('offline'))
    const failed = await mountPanel()
    expect(failed.text()).toContain('offline')
    expect(failed.find('[data-testid="members-list"]').exists()).toBe(false)
  })
})
