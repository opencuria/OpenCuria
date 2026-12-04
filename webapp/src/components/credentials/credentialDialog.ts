/** The dialogs the credentials panel opens for one credential: edit, delete, public key. */
import { ref, watch } from 'vue'
import type { Credential } from '@opencuria/client/types/credentials'

/** The credential the panel hands over; `null` while the dialog is not wanted. */
export interface CredentialDialogProps {
  credential: Credential | null
}

/** `close` tells the panel to clear its credential. */
export interface CredentialDialogEmits {
  close: []
}

interface CredentialDialogOptions {
  /** Whether a handed-over credential opens the dialog (default: every one). */
  accepts?: (credential: Credential) => boolean
  /** Prepares the dialog for the credential it opens for. */
  onOpen?: (credential: Credential) => void
  /** Clears the dialog's own state once it is closed. */
  onClosed?: () => void
  /** Tell the panel only after the close animation, in ms (default: at once). */
  closeDelayMs?: number
  /** Also open for the credential the dialog is mounted with. */
  immediate?: boolean
}

/**
 * Open state of a credential dialog: it opens whenever the panel hands over an
 * accepted credential, and `close` hides it before telling the panel.
 */
export function useCredentialDialog(
  props: Readonly<CredentialDialogProps>,
  emit: (event: 'close') => void,
  options: CredentialDialogOptions = {},
) {
  const open = ref(false)

  watch(
    () => props.credential,
    (credential) => {
      if (!credential || options.accepts?.(credential) === false) return
      open.value = true
      options.onOpen?.(credential)
    },
    { immediate: options.immediate ?? false },
  )

  function finishClose(): void {
    options.onClosed?.()
    emit('close')
  }

  function close(): void {
    open.value = false
    if (options.closeDelayMs) setTimeout(finishClose, options.closeDelayMs)
    else finishClose()
  }

  return { open, close }
}
