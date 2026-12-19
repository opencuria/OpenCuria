import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import CreateCredentialDialog from './CreateCredentialDialog.vue'
import { dialogStubs } from '@/components/ui/stubs.fixtures'

const credentialStore = vi.hoisted(() => ({
  services: [] as Record<string, unknown>[],
  servicesLoaded: true,
  servicesError: null as string | null,
  fetchServices: vi.fn(),
  createCredential: vi.fn(),
  connectOAuthService: vi.fn(),
}))
const auth = vi.hoisted(() => ({ isAdmin: false }))
vi.mock('@/stores/credentials', () => ({ useCredentialStore: () => credentialStore }))
vi.mock('@/stores/auth', () => ({ useAuthStore: () => auth }))

const oauth = {
  id: 'svc-oauth',
  name: 'Notion OAuth',
  slug: 'notion-oauth',
  description: '',
  credential_type: 'mcp_oauth',
  env_var_name: '',
  target_path: '',
  label: '',
  organization_id: 'org-1',
  oauth_server_url: 'https://mcp.notion.test/mcp',
  is_active: true,
}
const env = {
  id: 'svc-env',
  name: 'GitHub',
  slug: 'github',
  description: '',
  credential_type: 'env',
  env_var_name: 'GITHUB_TOKEN',
  target_path: '',
  label: '',
  organization_id: null,
  oauth_server_url: '',
  is_active: true,
}
const website = {
  ...env,
  id: 'svc-web',
  name: 'Website Login',
  slug: 'website-login',
  credential_type: 'website_login',
  env_var_name: '',
}
const stubs = {
  ...dialogStubs,
  Select: { template: '<div><slot /></div>' },
  SelectTrigger: { template: '<button><slot /></button>' },
  SelectValue: { template: '<span><slot /></span>' },
  SelectContent: { template: '<div><slot /></div>' },
  SelectItem: { template: '<div><slot /></div>' },
}
function mountDialog(serviceId: string) {
  return mount(CreateCredentialDialog, {
    props: { open: true, preselectedServiceId: serviceId, showTrigger: false },
    global: { stubs },
  })
}

describe('CreateCredentialDialog', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    credentialStore.services = [oauth, env, website]
    credentialStore.connectOAuthService.mockResolvedValue(true)
    credentialStore.createCredential.mockResolvedValue(true)
    auth.isAdmin = false
  })

  it('starts a service-specific OAuth connect with no password/token field', async () => {
    const wrapper = mountDialog('svc-oauth')
    await flushPromises()
    expect(wrapper.text()).toContain('Add Credential')
    expect(wrapper.text()).toContain('Authorize this account with the provider in this tab.')
    expect(wrapper.text()).not.toContain('Tokens remain encrypted')
    expect(wrapper.find('button[type="submit"]').text()).toBe('Connect')
    expect(wrapper.find('input[type="password"]').exists()).toBe(false)
    expect(wrapper.find('textarea').exists()).toBe(false)
    await wrapper.find('#create-credential-form').trigger('submit')
    await flushPromises()
    expect(credentialStore.connectOAuthService).toHaveBeenCalledWith('svc-oauth', undefined, false)
    expect(credentialStore.createCredential).not.toHaveBeenCalled()
  })

  it('keeps the OAuth form available after a failed connection without exposing tokens', async () => {
    credentialStore.connectOAuthService.mockResolvedValue(false)
    const wrapper = mountDialog('svc-oauth')
    await flushPromises()
    await wrapper.find('#create-credential-form').trigger('submit')
    await flushPromises()
    expect(wrapper.find('[role="alert"]').text()).toContain(
      'Unable to start the provider connection',
    )
    expect(wrapper.find('button[type="submit"]').attributes('disabled')).toBeUndefined()
    expect(wrapper.find('input[type="password"]').exists()).toBe(false)
    expect(wrapper.emitted('close')).toBeUndefined()
  })

  it('retains ordinary environment values for env credentials', async () => {
    const wrapper = mountDialog('svc-env')
    await flushPromises()
    expect(wrapper.find('input[type="password"]').exists()).toBe(true)
    await wrapper.find('input[type="password"]').setValue('secret')
    await wrapper.find('#create-credential-form').trigger('submit')
    await flushPromises()
    expect(credentialStore.createCredential).toHaveBeenCalledWith({
      service_id: 'svc-env',
      name: undefined,
      value: 'secret',
      organization_credential: false,
    })
  })

  it('stores a website login with write-only secrets and its origins', async () => {
    const wrapper = mountDialog('svc-web')
    await flushPromises()
    const submit = wrapper.find('button[type="submit"]')
    expect(submit.attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-testid="website-login-hint"]').exists()).toBe(true)
    await wrapper.find('#website-login-username').setValue('me@example.com')
    await wrapper.find('#website-login-password').setValue('hunter2')
    await wrapper.find('#website-login-totp').setValue('JBSWY3DPEHPK3PXP')
    await wrapper.find('#website-login-origins').setValue('https://github.com')
    expect(submit.attributes('disabled')).toBeUndefined()
    await wrapper.find('#create-credential-form').trigger('submit')
    await flushPromises()
    expect(credentialStore.createCredential).toHaveBeenCalledWith({
      service_id: 'svc-web',
      website_login: {
        username: 'me@example.com',
        password: 'hunter2',
        totp_seed: 'JBSWY3DPEHPK3PXP',
        allowed_origins: ['https://github.com'],
      },
      organization_credential: false,
    })
  })

  it('does not silently select inactive or cross-organization services', async () => {
    credentialStore.services = [{ ...env, is_active: false }]
    const wrapper = mountDialog('svc-env')
    await flushPromises()
    expect(wrapper.find('[data-testid="credential-service-context-error"]').text()).toContain(
      'inactive',
    )
    expect(wrapper.find('button[type="submit"]').attributes('disabled')).toBeDefined()
    expect(credentialStore.connectOAuthService).not.toHaveBeenCalled()
  })
})
