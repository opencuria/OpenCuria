import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { IssuedInvitation } from '@opencuria/client/types/account'
import { selectStubs } from '@/components/ui/stubs.fixtures'
import { inviteMember } from '@/services/organizations.api'
import InviteMemberDialog from './InviteMemberDialog.vue'

vi.mock('@/services/organizations.api', () => ({ inviteMember: vi.fn() }))

const ISSUED: IssuedInvitation = {
  id: 'inv-1',
  email: 'pat@example.com',
  role: 'admin',
  invited_by: 'Ada',
  created_at: '2026-12-10T00:00:00Z',
  expires_at: '2026-12-17T00:00:00Z',
  expired: false,
  url: 'https://oc.test/invite/abc',
  email_sent: true,
}

const FormDialog = {
  name: 'FormDialog',
  props: ['open', 'title', 'description', 'saving', 'canSubmit', 'error'],
  emits: ['update:open', 'submit'],
  template:
    '<form v-if="open" @submit.prevent="$emit(\'submit\')"><p class="description">{{ description }}</p><p class="error">{{ error }}</p><slot /></form>',
}

function mountDialog(emailEnabled = false) {
  const wrapper = mount(InviteMemberDialog, {
    props: {
      open: false,
      organizationId: 'org-1',
      emailEnabled,
      'onUpdate:open': (open: boolean) => wrapper.setProps({ open }),
    },
    global: { stubs: { ...selectStubs, FormDialog } },
  })
  return wrapper
}

describe('InviteMemberDialog', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('invites the trimmed address in the chosen role and hands over the link', async () => {
    vi.mocked(inviteMember).mockResolvedValue(ISSUED)
    const wrapper = mountDialog(true)
    await wrapper.setProps({ open: true })

    expect(wrapper.get('.description').text()).toContain('They get an email')
    wrapper.findComponent({ name: 'FormDialog' }).vm.$emit('submit')
    expect(inviteMember).not.toHaveBeenCalled()
    await wrapper.get('[data-testid="invite-member-email"]').setValue(' pat@example.com ')
    const role = wrapper.findComponent({ name: 'Select' })
    role.vm.$emit('update:modelValue', 'nonsense')
    role.vm.$emit('update:modelValue', 'admin')
    await wrapper.get('form').trigger('submit')
    await flushPromises()

    expect(inviteMember).toHaveBeenCalledWith('org-1', { email: 'pat@example.com', role: 'admin' })
    expect(wrapper.emitted('invited')).toEqual([[ISSUED]])
    expect(wrapper.props('open')).toBe(false)
  })

  it('keeps the form with the refusal and starts afresh when opened again', async () => {
    vi.mocked(inviteMember).mockRejectedValue(new Error('This person is a member already.'))
    const wrapper = mountDialog()
    await wrapper.setProps({ open: true })
    expect(wrapper.get('.description').text()).toContain('Copy the link')
    await wrapper.get('[data-testid="invite-member-email"]').setValue('bob@example.com')
    await wrapper.get('form').trigger('submit')
    await flushPromises()

    expect(wrapper.get('.error').text()).toBe('This person is a member already.')
    expect(wrapper.emitted('invited')).toBeUndefined()

    await wrapper.setProps({ open: false })
    await wrapper.setProps({ open: true })
    expect(wrapper.get('.error').text()).toBe('')
    expect(
      (wrapper.get('[data-testid="invite-member-email"]').element as HTMLInputElement).value,
    ).toBe('')
  })
})
