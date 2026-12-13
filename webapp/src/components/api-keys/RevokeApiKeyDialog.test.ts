import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import type { ApiKey } from '@opencuria/client/types/credentials'

import { useApiKeyStore } from '@/stores/apiKeys'
import { dialogStubs } from '@/components/ui/stubs.fixtures'
import RevokeApiKeyDialog from './RevokeApiKeyDialog.vue'

const KEY: ApiKey = {
  id: 'key-1',
  name: 'CI token',
  key_prefix: 'oc_ab12',
  is_active: true,
  created_at: '2026-01-01T00:00:00Z',
  last_used_at: null,
  expires_at: null,
  permissions: [],
}

const DialogStub = {
  props: ['open'],
  emits: ['update:open'],
  template: '<div :data-open="String(open)"><slot /></div>',
}

function mountDialog(apiKey: ApiKey | null = null) {
  return mount(RevokeApiKeyDialog, {
    props: { apiKey },
    global: { stubs: { ...dialogStubs, Dialog: DialogStub } },
  })
}

function button(wrapper: ReturnType<typeof mountDialog>, text: string) {
  const found = wrapper.findAll('button').find((candidate) => candidate.text() === text)
  if (!found) throw new Error(`no button ${text}`)
  return found
}

beforeEach(() => {
  setActivePinia(createPinia())
})

describe('RevokeApiKeyDialog', () => {
  it('opens for a key and names it', async () => {
    const wrapper = mountDialog()
    expect(wrapper.find('[data-open]').attributes('data-open')).toBe('false')
    await wrapper.setProps({ apiKey: KEY })
    expect(wrapper.find('[data-open]').attributes('data-open')).toBe('true')
    expect(wrapper.text()).toContain('CI token')
    expect(wrapper.text()).toContain('oc_ab12…')
    await wrapper.setProps({ apiKey: null })
    expect(wrapper.find('[data-open]').attributes('data-open')).toBe('false')
  })

  it('revokes the key and closes once the store succeeded', async () => {
    let finish!: (ok: boolean) => void
    const revoke = vi
      .spyOn(useApiKeyStore(), 'revokeKey')
      .mockReturnValue(new Promise((resolve) => (finish = resolve)))
    const wrapper = mountDialog(KEY)
    await button(wrapper, 'Revoke Key').trigger('click')
    expect(button(wrapper, 'Revoking…').attributes('disabled')).toBeDefined()
    expect(button(wrapper, 'Cancel').attributes('disabled')).toBeDefined()
    finish(true)
    await flushPromises()
    expect(revoke).toHaveBeenCalledWith('key-1')
    expect(wrapper.emitted('close')).toHaveLength(1)
    expect(button(wrapper, 'Revoke Key').attributes('disabled')).toBeUndefined()
  })

  it('stays open when revoking failed', async () => {
    vi.spyOn(useApiKeyStore(), 'revokeKey').mockResolvedValue(false)
    const wrapper = mountDialog(KEY)
    await button(wrapper, 'Revoke Key').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('close')).toBeUndefined()
  })

  it('closes on cancel or dismiss without revoking', async () => {
    const revoke = vi.spyOn(useApiKeyStore(), 'revokeKey')
    const wrapper = mountDialog(KEY)
    await button(wrapper, 'Cancel').trigger('click')
    wrapper.findComponent(DialogStub).vm.$emit('update:open', true)
    wrapper.findComponent(DialogStub).vm.$emit('update:open', false)
    expect(wrapper.emitted('close')).toHaveLength(2)
    expect(revoke).not.toHaveBeenCalled()
  })
})
