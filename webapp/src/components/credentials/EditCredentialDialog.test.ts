import { createPinia, setActivePinia } from 'pinia'
import { afterEach, assert, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import EditCredentialDialog from './EditCredentialDialog.vue'
import type { Credential } from '@opencuria/client/types/credentials'
import { dialogStubs } from '@/components/ui/stubs.fixtures'
import { buildCredential } from '@opencuria/client/types/credentials.fixtures'

enableAutoUnmount(afterEach)
afterEach(() => vi.useRealTimers())

const credentialStore = vi.hoisted(() => ({ updateCredential: vi.fn() }))
vi.mock('@/stores/credentials', () => ({ useCredentialStore: () => credentialStore }))

const credential: Credential = buildCredential({
  id: 'oauth-1',
  name: 'Notion Work',
  service_id: 'svc-oauth',
  service_name: 'Notion OAuth',
  service_slug: 'notion-oauth',
  credential_type: 'mcp_oauth',
  created_by_id: 1,
  created_at: '2026-01-01',
  updated_at: '2026-01-01',
  oauth_connected: true,
  oauth_status: 'connected',
})
const stubs = {
  ...dialogStubs,
  DialogTitle: { template: '<h2><slot /></h2>' },
  DialogDescription: { template: '<p><slot /></p>' },
}
async function mountDialog(values: Partial<Credential> = {}) {
  const wrapper = mount(EditCredentialDialog, {
    props: { credential: null },
    global: { stubs },
  })
  await wrapper.setProps({ credential: { ...credential, ...values } })
  return wrapper
}

describe('EditCredentialDialog', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.useFakeTimers()
    vi.clearAllMocks()
    credentialStore.updateCredential.mockResolvedValue(true)
  })

  it('uses the common edit dialog for OAuth names without token fields or extra explanations', async () => {
    const wrapper = await mountDialog()
    expect(wrapper.find('h2').text()).toBe('Edit Credential')
    expect(wrapper.text()).toContain('Update the credential name.')
    expect(wrapper.text()).not.toMatch(/token|provider-managed/i)
    expect(wrapper.findAll('input')).toHaveLength(1)
    expect(wrapper.find('input[type="password"]').exists()).toBe(false)
    expect(wrapper.find('textarea').exists()).toBe(false)
    await wrapper.find('input').setValue('Notion Team')
    await wrapper.find('#edit-credential-form').trigger('submit')
    await flushPromises()
    expect(credentialStore.updateCredential).toHaveBeenCalledWith('oauth-1', {
      name: 'Notion Team',
    })
  })
  it('edits a website login without showing its secrets and sends only changes', async () => {
    const login = {
      credential_type: 'website_login' as const,
      name: 'GitHub',
      username: 'me@example.com',
      allowed_origins: ['https://github.com'],
    }
    const wrapper = await mountDialog(login)
    expect(wrapper.get<HTMLInputElement>('#website-login-username').element.value).toBe(
      'me@example.com',
    )
    expect(wrapper.get<HTMLInputElement>('#website-login-password').element.value).toBe('')
    expect(wrapper.get<HTMLTextAreaElement>('#website-login-origins').element.value).toBe(
      'https://github.com',
    )
    await wrapper.find('#edit-credential-form').trigger('submit')
    await flushPromises()
    expect(credentialStore.updateCredential).not.toHaveBeenCalled()

    const edited = await mountDialog(login)
    await edited.get('#website-login-password').setValue('new-password')
    await edited
      .get('#website-login-origins')
      .setValue('https://github.com\nhttps://gist.github.com')
    await edited.find('#edit-credential-form').trigger('submit')
    await flushPromises()
    expect(credentialStore.updateCredential).toHaveBeenCalledWith('oauth-1', {
      website_login: {
        username: 'me@example.com',
        password: 'new-password',
        allowed_origins: ['https://github.com', 'https://gist.github.com'],
      },
    })
  })

  it('discards edited names and secrets on Cancel without any automatic writes', async () => {
    const wrapper = await mountDialog({ credential_type: 'env', env_var_name: 'TOKEN' })
    await wrapper.get('input').setValue('Draft name')
    await wrapper.get('input[type="password"]').setValue('draft-secret')
    await vi.advanceTimersByTimeAsync(1000)
    expect(credentialStore.updateCredential).not.toHaveBeenCalled()
    const cancel = wrapper.findAll('button').find((button) => button.text() === 'Cancel')
    assert.exists(cancel)
    await cancel.trigger('click')
    expect(wrapper.emitted('close')).toHaveLength(1)
    wrapper.unmount()
    expect(credentialStore.updateCredential).not.toHaveBeenCalled()
  })

  it('keeps failed changes visible and closes only after a successful Save', async () => {
    credentialStore.updateCredential.mockResolvedValueOnce(false)
    const wrapper = await mountDialog()
    await wrapper.get('input').setValue('Updated name')
    await wrapper.get('#edit-credential-form').trigger('submit')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('Failed to update')
    expect(wrapper.emitted('close')).toBeUndefined()
    expect((wrapper.get('input').element as HTMLInputElement).value).toBe('Updated name')
    await wrapper.get('#edit-credential-form').trigger('submit')
    await flushPromises()
    expect(credentialStore.updateCredential).toHaveBeenCalledTimes(2)
    expect(wrapper.emitted('close')).toHaveLength(1)
  })
})
