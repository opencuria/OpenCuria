import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { buildCredential } from '@opencuria/client/types/credentials.fixtures'

import { useCredentialStore } from '@/stores/credentials'
import { dialogStubs } from '@/components/ui/stubs.fixtures'
import DeleteCredentialDialog from './DeleteCredentialDialog.vue'

const CREDENTIAL = buildCredential({ id: 'cred-7', name: 'GitHub token' })

function mountDialog() {
  return mount(DeleteCredentialDialog, {
    props: { credential: null },
    global: { stubs: dialogStubs },
  })
}

function button(wrapper: ReturnType<typeof mountDialog>, text: string) {
  const found = wrapper.findAll('button').find((candidate) => candidate.text() === text)
  if (!found) throw new Error(`no button ${text}`)
  return found
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.useFakeTimers()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('DeleteCredentialDialog', () => {
  it('deletes the credential and tells the panel after the close animation', async () => {
    let finish!: (deleted: boolean) => void
    const remove = vi
      .spyOn(useCredentialStore(), 'deleteCredential')
      .mockReturnValue(new Promise((resolve) => (finish = resolve)))
    const wrapper = mountDialog()
    await wrapper.setProps({ credential: CREDENTIAL })
    expect(wrapper.text()).toContain('GitHub token')
    await button(wrapper, 'Delete').trigger('click')
    expect(remove).toHaveBeenCalledWith('cred-7')
    expect(button(wrapper, 'Deleting…').attributes('disabled')).toBeDefined()
    finish(true)
    await flushPromises()
    expect(wrapper.emitted('close')).toBeUndefined()
    vi.advanceTimersByTime(200)
    expect(wrapper.emitted('close')).toHaveLength(1)
  })

  it('stays open when the deletion is refused', async () => {
    vi.spyOn(useCredentialStore(), 'deleteCredential').mockResolvedValue(false)
    const wrapper = mountDialog()
    await wrapper.setProps({ credential: CREDENTIAL })
    await button(wrapper, 'Delete').trigger('click')
    await flushPromises()
    vi.advanceTimersByTime(500)
    expect(wrapper.emitted('close')).toBeUndefined()
    expect(button(wrapper, 'Delete').attributes('disabled')).toBeUndefined()
  })

  it('does nothing without a credential and closes on cancel', async () => {
    const remove = vi.spyOn(useCredentialStore(), 'deleteCredential')
    const wrapper = mountDialog()
    await button(wrapper, 'Delete').trigger('click')
    expect(remove).not.toHaveBeenCalled()
    await button(wrapper, 'Cancel').trigger('click')
    vi.advanceTimersByTime(200)
    expect(wrapper.emitted('close')).toHaveLength(1)
  })
})
