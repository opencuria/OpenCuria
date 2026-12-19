import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { buildCredential } from '@opencuria/client/types/credentials.fixtures'
import { dialogStubs } from '@/components/ui/stubs.fixtures'
import CredentialUsageDialog from './CredentialUsageDialog.vue'

enableAutoUnmount(afterEach)

const credentialStore = vi.hoisted(() => ({ getUsage: vi.fn() }))
vi.mock('@/stores/credentials', () => ({ useCredentialStore: () => credentialStore }))

const login = buildCredential({ id: 'login-1', name: 'GitHub', credential_type: 'website_login' })

describe('CredentialUsageDialog', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('lists who used the login where, never its values', async () => {
    credentialStore.getUsage.mockResolvedValue([
      {
        id: 'u1',
        created_at: new Date().toISOString(),
        user_label: 'Ada',
        workspace_name: 'dev',
        origin: 'https://github.com',
        result: 'submitted',
      },
      {
        id: 'u2',
        created_at: new Date().toISOString(),
        user_label: '',
        workspace_name: '',
        origin: 'http://evil.test',
        result: 'origin_not_allowed',
      },
    ])
    const wrapper = mount(CredentialUsageDialog, {
      props: { credential: null },
      global: { stubs: dialogStubs },
    })
    await wrapper.setProps({ credential: login })
    await flushPromises()

    expect(credentialStore.getUsage).toHaveBeenCalledWith('login-1')
    const rows = wrapper.findAll('[data-testid="credential-usage"] li')
    expect(rows).toHaveLength(2)
    expect(rows[0]?.text()).toContain('Signed in on https://github.com')
    expect(rows[0]?.text()).toContain('Ada · dev')
    expect(rows[1]?.text()).toContain('Refused: origin not allowed')
  })

  it('shows an empty log and ignores other credential types', async () => {
    credentialStore.getUsage.mockResolvedValue(null)
    const wrapper = mount(CredentialUsageDialog, {
      props: { credential: null },
      global: { stubs: dialogStubs },
    })
    await wrapper.setProps({ credential: buildCredential({ credential_type: 'env' }) })
    await flushPromises()
    expect(credentialStore.getUsage).not.toHaveBeenCalled()
    await wrapper.setProps({ credential: login })
    await flushPromises()
    expect(wrapper.text()).toContain('Not used yet.')
  })
})
