import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

import { useGitStore } from '@/stores/git'
import { dialogStubs } from '@/components/ui/stubs.fixtures'
import GitDropStashDialog from './GitDropStashDialog.vue'

vi.mock('@/services/git.api', () => import('./gitApi.fixtures'))

const DialogStub = { props: ['open'], emits: ['update:open'], template: '<div><slot /></div>' }

function mountDialog(selector = 'stash@{0}') {
  return mount(GitDropStashDialog, {
    props: { open: true, selector },
    global: { stubs: { ...dialogStubs, Dialog: DialogStub } },
  })
}

beforeEach(() => {
  setActivePinia(createPinia())
})

describe('GitDropStashDialog', () => {
  it('drops the stash and closes once it is gone', async () => {
    let finish!: (ok: boolean) => void
    const drop = vi
      .spyOn(useGitStore(), 'dropStash')
      .mockReturnValue(new Promise((resolve) => (finish = resolve)))
    const wrapper = mountDialog()
    expect(wrapper.text()).toContain('stash@{0}')
    await wrapper.get('[data-testid="git-drop-stash-confirm"]').trigger('click')
    expect(drop).toHaveBeenCalledWith('stash@{0}')
    expect(wrapper.get('[data-testid="git-drop-stash-confirm"]').text()).toBe('Dropping…')
    await wrapper.get('[data-testid="git-drop-stash-cancel"]').trigger('click')
    wrapper.getComponent(DialogStub).vm.$emit('update:open', false)
    expect(wrapper.emitted('update:open')).toBeUndefined()
    finish(true)
    await flushPromises()
    expect(wrapper.emitted('update:open')).toEqual([[false]])
  })

  it('stays open when dropping failed', async () => {
    vi.spyOn(useGitStore(), 'dropStash').mockResolvedValue(false)
    const wrapper = mountDialog()
    await wrapper.get('[data-testid="git-drop-stash-confirm"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('update:open')).toBeUndefined()
    expect(wrapper.get('[data-testid="git-drop-stash-confirm"]').text()).toBe('Drop stash')
  })

  it('needs a selector and closes on cancel', async () => {
    const drop = vi.spyOn(useGitStore(), 'dropStash')
    const wrapper = mountDialog('  ')
    const confirm = wrapper.get('[data-testid="git-drop-stash-confirm"]')
    expect(confirm.attributes('disabled')).toBeDefined()
    await confirm.trigger('click')
    expect(drop).not.toHaveBeenCalled()
    await wrapper.get('[data-testid="git-drop-stash-cancel"]').trigger('click')
    expect(wrapper.emitted('update:open')).toEqual([[false]])
  })
})
