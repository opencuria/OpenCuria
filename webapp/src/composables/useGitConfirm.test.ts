import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick, ref } from 'vue'
import { useGitConfirm } from './useGitConfirm'

function setup(run: () => Promise<boolean>, ready = true) {
  const open = ref(true)
  const close = vi.fn()
  const confirm = useGitConfirm({ open: () => open.value, ready: () => ready, run, close })
  return { open, close, ...confirm }
}

describe('useGitConfirm', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('closes after a successful operation and runs it once while submitting', async () => {
    let finish: (ok: boolean) => void = () => undefined
    const run = vi.fn(
      () =>
        new Promise<boolean>((resolve) => {
          finish = resolve
        }),
    )
    const dialog = setup(run)
    const first = dialog.confirm()
    expect(dialog.submitting.value).toBe(true)
    expect(dialog.canConfirm.value).toBe(false)
    await dialog.confirm()
    dialog.requestClose()
    expect(dialog.close).not.toHaveBeenCalled()
    finish(true)
    await first
    expect(run).toHaveBeenCalledTimes(1)
    expect(dialog.close).toHaveBeenCalledTimes(1)
    expect(dialog.submitting.value).toBe(false)
  })

  it('stays open when the operation fails', async () => {
    const run = vi.fn(() => Promise.resolve(false))
    const dialog = setup(run)
    await dialog.confirm()
    expect(run).toHaveBeenCalledTimes(1)
    expect(dialog.close).not.toHaveBeenCalled()
    expect(dialog.canConfirm.value).toBe(true)
  })

  it('does not run when the dialog is not ready and resets on reopening', async () => {
    const run = vi.fn(() => Promise.resolve(true))
    const dialog = setup(run, false)
    await dialog.confirm()
    expect(run).not.toHaveBeenCalled()

    dialog.submitting.value = true
    dialog.open.value = false
    await nextTick()
    dialog.open.value = true
    await nextTick()
    expect(dialog.submitting.value).toBe(false)
  })
})
