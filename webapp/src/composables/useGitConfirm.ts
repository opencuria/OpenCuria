import { computed, ref, watch } from 'vue'
import type { ComputedRef, Ref } from 'vue'
import { useGitStore } from '@/stores/git'

interface GitConfirmOptions {
  open: () => boolean
  /** The dialog's own conditions for running the operation. */
  ready: () => boolean
  /** Runs the store operation; resolves whether the dialog closes. */
  run: () => Promise<boolean>
  close: () => void
}

interface GitConfirm {
  submitting: Ref<boolean>
  canConfirm: ComputedRef<boolean>
  /** Close unless the operation is still running. */
  requestClose: () => void
  confirm: () => Promise<void>
}

/**
 * State of a git dialog that confirms one store operation: it runs while no
 * other git operation is busy, closes only when the operation says so, and
 * `submitting` blocks double submits.
 */
export function useGitConfirm({ open, ready, run, close }: GitConfirmOptions): GitConfirm {
  const store = useGitStore()
  const submitting = ref(false)

  watch(open, (isOpen) => {
    if (isOpen) submitting.value = false
  })

  const canConfirm = computed(() => !submitting.value && store.busyOperation === null && ready())

  function requestClose(): void {
    if (!submitting.value) close()
  }

  async function confirm(): Promise<void> {
    if (!canConfirm.value) return
    submitting.value = true
    try {
      if (await run()) close()
    } finally {
      submitting.value = false
    }
  }

  return { submitting, canConfirm, requestClose, confirm }
}
