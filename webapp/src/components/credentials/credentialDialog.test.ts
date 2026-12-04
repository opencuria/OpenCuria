import { effectScope, nextTick, reactive } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { Credential } from '@opencuria/client/types/credentials'
import { buildCredential } from '@opencuria/client/types/credentials.fixtures'
import { useCredentialDialog } from './credentialDialog'
import type { CredentialDialogProps } from './credentialDialog'

const sshKey: Credential = buildCredential({ id: 'ssh-1', has_public_key: true })
const envVar: Credential = buildCredential({ id: 'env-1', has_public_key: false })

function setup(
  credential: Credential | null,
  options: Parameters<typeof useCredentialDialog>[2] = {},
) {
  const props = reactive<CredentialDialogProps>({ credential })
  const emit = vi.fn<(event: 'close') => void>()
  const scope = effectScope()
  const dialog = scope.run(() => useCredentialDialog(props, emit, options))
  if (!dialog) throw new Error('effect scope did not run')
  return { props, emit, dialog }
}

afterEach(() => {
  vi.useRealTimers()
})

describe('useCredentialDialog', () => {
  it('opens for every handed-over credential and prepares itself for it', async () => {
    const onOpen = vi.fn()
    const { props, dialog } = setup(null, { onOpen })
    expect(dialog.open.value).toBe(false)

    props.credential = envVar
    await nextTick()

    expect(dialog.open.value).toBe(true)
    expect(onOpen).toHaveBeenCalledWith(envVar)
  })

  it('opens for the mounted credential only when asked to', async () => {
    const lazy = setup(envVar)
    const eager = setup(envVar, { immediate: true })
    await nextTick()

    expect(lazy.dialog.open.value).toBe(false)
    expect(eager.dialog.open.value).toBe(true)
  })

  it('stays closed for credentials it does not accept', async () => {
    const onOpen = vi.fn()
    const { props, dialog } = setup(null, {
      accepts: (credential) => credential.has_public_key,
      onOpen,
    })

    props.credential = envVar
    await nextTick()
    expect(dialog.open.value).toBe(false)
    expect(onOpen).not.toHaveBeenCalled()

    props.credential = sshKey
    await nextTick()
    expect(dialog.open.value).toBe(true)
    expect(onOpen).toHaveBeenCalledWith(sshKey)
  })

  it('closes, clears its state and tells the panel at once by default', () => {
    const onClosed = vi.fn()
    const { emit, dialog } = setup(envVar, { immediate: true, onClosed })

    dialog.close()

    expect(dialog.open.value).toBe(false)
    expect(onClosed).toHaveBeenCalledOnce()
    expect(emit).toHaveBeenCalledWith('close')
  })

  it('tells the panel only after the close animation when delayed', () => {
    vi.useFakeTimers()
    const onClosed = vi.fn()
    const { emit, dialog } = setup(sshKey, { immediate: true, onClosed, closeDelayMs: 200 })

    dialog.close()
    expect(dialog.open.value).toBe(false)
    expect(onClosed).not.toHaveBeenCalled()
    expect(emit).not.toHaveBeenCalled()

    vi.advanceTimersByTime(200)
    expect(onClosed).toHaveBeenCalledOnce()
    expect(emit).toHaveBeenCalledWith('close')
  })
})
