/**
 * Hand a workspace dialog's configuration to the credential settings and back:
 * save it as a draft, route to the credentials tab, and restore it when the
 * dialog mounts again with the draft ID.
 */

import { onUnmounted, readonly, ref, watch, type Ref } from 'vue'
import { useRouter } from 'vue-router'
import {
  readWorkspaceDraft,
  removeWorkspaceDraft,
  saveWorkspaceDraft,
  type WorkspaceDraftFields,
} from '@/lib/workspaceDraft'
import { useAuthStore } from '@/stores/auth'
import { useNotificationStore } from '@/stores/notifications'

/** Fields reset only after the dialog's close animation. */
const RESET_DELAY_MS = 200

export interface WorkspaceDraftHandoffOptions {
  open: Ref<boolean>
  /** Clear the form once the dialog has closed. */
  resetFields: () => void
  /** Draft to restore once the signed-in user and organization are known. */
  resumeDraftId?: () => string | undefined
  /** Apply a restored draft; return false when it belongs to another dialog. */
  restore?: (fields: WorkspaceDraftFields) => boolean
  onSaveError?: (message: string) => void
  /** Called right before the dialog closes for the handoff. */
  onHandoff?: () => void
}

export interface CredentialLink {
  serviceId?: string
  reconnectId?: string
}

/** Route a draft may return to: the workspace list or page it was started from. */
export function workspaceReturnPath(path: string): string {
  return path === '/workspaces' || /^\/workspaces\/[\w-]+$/.test(path) ? path : '/'
}

/** Restore the draft to resume once the signed-in user and organization are known. */
function watchDraftRestore(
  options: WorkspaceDraftHandoffOptions,
  restoringDraftId: Ref<string | null>,
  draftError: Ref<string | null>,
): void {
  const { resumeDraftId, restore } = options
  if (!resumeDraftId || !restore) return
  const authStore = useAuthStore()
  watch(
    [
      resumeDraftId,
      () => authStore.initialized,
      () => authStore.user?.id,
      () => authStore.activeOrganizationId,
    ],
    ([id, initialized, userId, organizationId]) => {
      if (!id || !initialized || userId === undefined || !organizationId) return
      const result = readWorkspaceDraft(id, { userId, organizationId })
      if (result.status !== 'ok' || !restore(result.draft.fields)) {
        const reason = result.status === 'ok' ? 'mismatch' : result.status
        draftError.value = `Workspace draft could not be restored (${reason}). Start a new configuration.`
        return
      }
      restoringDraftId.value = id
      options.open.value = true
    },
    { immediate: true },
  )
}

export function useWorkspaceDraftHandoff(options: WorkspaceDraftHandoffOptions) {
  const router = useRouter()
  const authStore = useAuthStore()
  const notifications = useNotificationStore()
  const restoringDraftId = ref<string | null>(null)
  const draftError = ref<string | null>(null)
  let resetTimer: ReturnType<typeof setTimeout> | undefined

  watchDraftRestore(options, restoringDraftId, draftError)

  watch(options.open, (isOpen) => {
    if (isOpen && resetTimer) {
      clearTimeout(resetTimer)
      resetTimer = undefined
    }
  })
  onUnmounted(() => {
    if (resetTimer) clearTimeout(resetTimer)
  })

  /** Forget the restored draft once its configuration was applied or abandoned. */
  function discardDraft(): void {
    if (restoringDraftId.value) removeWorkspaceDraft(restoringDraftId.value)
    restoringDraftId.value = null
  }

  function close(): void {
    options.open.value = false
    discardDraft()
    if (resetTimer) clearTimeout(resetTimer)
    resetTimer = setTimeout(() => {
      if (options.open.value) return
      options.resetFields()
      draftError.value = null
      resetTimer = undefined
    }, RESET_DELAY_MS)
  }

  /** Save the configuration and open the credential settings, which return to it. */
  async function handoff(
    fields: WorkspaceDraftFields,
    returnPath: string,
    link: CredentialLink = {},
  ): Promise<void> {
    const result = saveWorkspaceDraft(
      fields,
      { userId: authStore.user?.id ?? '', organizationId: authStore.activeOrganizationId ?? '' },
      returnPath,
    )
    if (result.error) {
      draftError.value = result.error
      options.onSaveError?.(result.error)
      notifications.error('Draft not saved', result.error)
      return
    }
    // The new draft supersedes the restored one.
    discardDraft()
    options.onHandoff?.()
    close()
    await router.push({
      path: '/',
      query: {
        settings: 'credentials',
        ...(link.serviceId ? { add_credential: link.serviceId } : {}),
        ...(link.reconnectId ? { reconnect_credential: link.reconnectId } : {}),
        workspace_draft: result.id,
      },
    })
  }

  return {
    restoringDraftId: readonly(restoringDraftId),
    draftError,
    close,
    discardDraft,
    handoff,
  }
}
