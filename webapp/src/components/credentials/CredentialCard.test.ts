import { beforeEach, describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import type { Credential } from '@opencuria/client/types/credentials'
import { buildCredential } from '@opencuria/client/types/credentials.fixtures'

import { useAuthStore } from '@/stores/auth'
import CredentialCard from './CredentialCard.vue'

function signIn(role: 'admin' | 'member', userId = 7): void {
  const auth = useAuthStore()
  auth.user = {
    id: userId,
    email: 'me@example.test',
    first_name: '',
    last_name: '',
    is_instance_admin: false,
    has_password: true,
  }
  auth.organizations = [{ id: 'org-1', name: 'Acme', slug: 'acme', role, created_at: '' }]
  auth.activeOrganizationId = 'org-1'
}

function mountCard(overrides: Partial<Credential> = {}, reconnecting = false) {
  return mount(CredentialCard, {
    props: { credential: buildCredential({ id: 'c1', ...overrides }), reconnecting },
  })
}

function labels(wrapper: ReturnType<typeof mountCard>): (string | undefined)[] {
  return wrapper.findAll('button').map((button) => button.attributes('aria-label'))
}

beforeEach(() => {
  setActivePinia(createPinia())
})

describe('CredentialCard', () => {
  it('lets the owner manage a personal credential, nobody else', () => {
    signIn('member', 7)
    const own = mountCard({ scope: 'personal', created_by_id: 7, credential_type: 'ssh_key' })
    expect(own.text()).toContain('Personal')
    expect(own.text()).toContain('SSH Key')
    expect(labels(own)).toEqual(['Edit credential', 'Delete credential'])
    signIn('admin', 8)
    expect(labels(mountCard({ scope: 'personal', created_by_id: 7 }))).toEqual([])
  })

  it('shows a website login by user name and origins, with its usage to everyone', async () => {
    signIn('member', 7)
    const card = mountCard({
      scope: 'organization',
      credential_type: 'website_login',
      username: 'bot@example.test',
      allowed_origins: ['https://a.test', 'https://b.test'],
    })
    expect(card.text()).toContain('Website login')
    expect(card.text()).toContain('bot@example.test')
    expect(card.text()).toContain('https://a.test, https://b.test')
    expect(labels(card)).toEqual(['Usage'])
    await card.get('[data-testid="credential-usage-c1"]').trigger('click')
    expect(card.emitted('usage')).toHaveLength(1)
  })

  it('lets only admins manage organization credentials', () => {
    signIn('member')
    expect(labels(mountCard({ scope: 'organization', has_public_key: true }))).toEqual([
      'View public key',
    ])
    signIn('admin')
    const admin = mountCard({ scope: 'organization', credential_type: 'file' })
    expect(admin.text()).toContain('Organization')
    expect(admin.text()).toContain('File')
    expect(labels(admin)).toEqual(['Edit credential', 'Delete credential'])
  })

  it('emits the action with the credential', async () => {
    signIn('admin')
    const wrapper = mountCard({ scope: 'organization', has_public_key: true })
    for (const label of ['View public key', 'Edit credential', 'Delete credential']) {
      await wrapper.get(`[aria-label="${label}"]`).trigger('click')
    }
    const credential = wrapper.props('credential')
    expect(wrapper.emitted('viewPublicKey')).toEqual([[credential]])
    expect(wrapper.emitted('edit')).toEqual([[credential]])
    expect(wrapper.emitted('delete')).toEqual([[credential]])
  })

  it('offers reconnect and disconnect by OAuth connection state', async () => {
    signIn('admin')
    const oauth = { scope: 'organization', credential_type: 'mcp_oauth' } as const
    const fresh = mountCard(oauth)
    expect(fresh.text()).toContain('Not connected')
    expect(fresh.text()).toContain('OAuth')
    expect(fresh.find('[data-testid="oauth-reconnect-c1"]').exists()).toBe(true)
    expect(fresh.find('[data-testid="oauth-disconnect-c1"]').exists()).toBe(false)

    const connected = mountCard({ ...oauth, oauth_connected: true })
    expect(connected.text()).toContain('Connected')
    expect(connected.find('[data-testid="oauth-reconnect-c1"]').exists()).toBe(false)
    await connected.get('[data-testid="oauth-disconnect-c1"]').trigger('click')
    expect(connected.emitted('disconnect')).toHaveLength(1)

    const expired = mountCard({ ...oauth, oauth_reconnect_required: true }, true)
    expect(expired.text()).toContain('Reconnect required')
    const reconnect = expired.get('[data-testid="oauth-reconnect-c1"]')
    expect(reconnect.attributes('disabled')).toBeDefined()
    expect(expired.find('[data-testid="oauth-disconnect-c1"]').exists()).toBe(true)
  })

  it('shows where an environment or file credential lands', () => {
    signIn('member')
    const env = mountCard({ env_var_name: 'GITHUB_TOKEN' })
    expect(env.text()).toContain('GITHUB_TOKEN')
    expect(env.text()).toContain('ENV')
    expect(mountCard({ target_path: '/home/u/.netrc' }).text()).toContain('/home/u/.netrc')
  })
})
