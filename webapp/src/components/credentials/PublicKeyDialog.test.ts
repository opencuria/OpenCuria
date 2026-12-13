import { assert, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

import { useNotificationStore } from '@/stores/notifications'
import PublicKeyDialog from './PublicKeyDialog.vue'
import type { Credential } from '@opencuria/client/types/credentials'
import { dialogStubs } from '@/components/ui/stubs.fixtures'
import { buildCredential } from '@opencuria/client/types/credentials.fixtures'

const credentialStore = vi.hoisted(() => ({ getPublicKey: vi.fn() }))
vi.mock('@/stores/credentials', () => ({ useCredentialStore: () => credentialStore }))

const credential: Credential = buildCredential({
  id: 'cred-1',
  name: 'SSH key',
  service_id: 'svc-1',
  service_name: 'GitHub',
  service_slug: 'github',
  credential_type: 'ssh_key',
  has_public_key: true,
  created_by_id: 1,
})

describe('PublicKeyDialog copy controls', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    credentialStore.getPublicKey.mockResolvedValue('ssh-ed25519 AAAA public-key')
  })

  it('provides independent copy feedback for both public-key controls', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.assign(navigator, { clipboard: { writeText } })
    const notificationInfo = vi.spyOn(useNotificationStore(), 'info')
    const wrapper = mount(PublicKeyDialog, {
      props: { credential: null },
      global: { stubs: dialogStubs },
    })
    await wrapper.setProps({ credential })
    await flushPromises()

    const copies = wrapper.findAllComponents({ name: 'CopyButton' })
    expect(copies).toHaveLength(2)
    expect(copies.map((copy) => copy.props('label'))).toEqual(['public key', 'public key'])
    const [first, second] = copies
    assert.exists(first)
    assert.exists(second)
    await first.trigger('click')
    await flushPromises()

    expect(writeText).toHaveBeenCalledWith('ssh-ed25519 AAAA public-key')
    expect(first.attributes('aria-label')).toBe('Copied')
    expect(second.attributes('aria-label')).toBe('Copy public key')
    expect(notificationInfo).not.toHaveBeenCalled()
  })
})
