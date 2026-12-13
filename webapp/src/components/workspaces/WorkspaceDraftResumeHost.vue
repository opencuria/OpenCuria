<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { useWorkspaceStore } from '@/stores/workspaces'
import { useNotificationStore } from '@/stores/notifications'
import { readWorkspaceDraft, removeWorkspaceDraft } from '@/lib/workspaceDraft'
import CreateWorkspaceDialog from './CreateWorkspaceDialog.vue'
import EditWorkspaceDialog from './EditWorkspaceDialog.vue'
import type { WorkspaceDraft } from '@/lib/workspaceDraft'
import type { Workspace } from '@opencuria/client/types/workspaces'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const workspaces = useWorkspaceStore()
const notifications = useNotificationStore()
const draft = ref<WorkspaceDraft | null>(null)
const createOpen = ref(false)
const createDraftId = ref<string>()
const editWorkspace = ref<Workspace | null>(null)
const editDraftId = ref<string>()
const editOpen = ref(false)
const invalidMessage = ref<string | null>(null)
const resumeId = computed(() =>
  typeof route.query['resume_workspace'] === 'string' ? route.query['resume_workspace'] : null,
)
let resumeGeneration = 0
let disposed = false

interface DraftScope {
  userId: number
  organizationId: string
}

function showUnavailable(message: string): void {
  invalidMessage.value = message
  notifications.error('Draft unavailable', message)
}

/** Drop the handled query parameter and drafts of an earlier resume. */
function startResume(id: string): void {
  const query = { ...route.query }
  delete query['resume_workspace']
  void router.replace({ path: route.path, query }).catch(() => undefined)
  if (createDraftId.value && createDraftId.value !== id) removeWorkspaceDraft(createDraftId.value)
  if (editDraftId.value && editDraftId.value !== id) removeWorkspaceDraft(editDraftId.value)
  clearEdit()
  createDraftId.value = id
}

/** The resume still belongs to the latest request, account and organization. */
function resumeCurrent(requestId: number, scope: DraftScope): boolean {
  return (
    !disposed &&
    requestId === resumeGeneration &&
    auth.activeOrganizationId === scope.organizationId &&
    auth.user?.id === scope.userId
  )
}

/** Reopen the edit dialog of the draft's workspace once the list is loaded. */
async function resumeEdit(
  id: string,
  workspaceId: string | undefined,
  scope: DraftScope,
): Promise<void> {
  const requestId = resumeGeneration
  await workspaces.fetchWorkspaces()
  if (!resumeCurrent(requestId, scope)) return
  const target = workspaces.workspaces.find((entry) => entry.id === workspaceId)
  if (!target) {
    removeWorkspaceDraft(id)
    showUnavailable(
      'The workspace for this edit draft is no longer available in the current organization.',
    )
    return
  }
  editWorkspace.value = target
  editDraftId.value = id
  editOpen.value = true
}

async function resumeDraft(id: string, scope: DraftScope): Promise<void> {
  resumeGeneration += 1
  startResume(id)
  const result = readWorkspaceDraft(id, scope)
  if (result.status !== 'ok') {
    showUnavailable(`Workspace draft is unavailable (${result.status}). No workspace was changed.`)
    return
  }
  draft.value = result.draft
  invalidMessage.value = null
  const fields = result.draft.fields
  if (fields.mode === 'edit') await resumeEdit(id, fields.workspaceId, scope)
}

watch(
  [resumeId, () => auth.initialized, () => auth.user?.id, () => auth.activeOrganizationId],
  async ([id, initialized, userId, organizationId]) => {
    if (!id || !initialized || userId === undefined || !organizationId) return
    await resumeDraft(id, { userId, organizationId })
  },
  { immediate: true },
)
watch(
  [() => auth.user?.id, () => auth.activeOrganizationId],
  ([userId, organizationId], [previousUserId, previousOrganizationId]) => {
    if (
      previousUserId === undefined ||
      (userId === previousUserId && organizationId === previousOrganizationId)
    )
      return
    resumeGeneration += 1
    clearCreate()
    clearEdit()
    invalidMessage.value =
      'Account or organization changed. The saved workspace draft is no longer available.'
  },
)
onUnmounted(() => {
  disposed = true
  resumeGeneration += 1
})

watch(editOpen, (value) => {
  if (!value) clearEdit()
})
function clearCreate(): void {
  createOpen.value = false
  createDraftId.value = undefined
}
function clearEdit(): void {
  editOpen.value = false
  editDraftId.value = undefined
  editWorkspace.value = null
}
</script>

<template>
  <div
    v-if="invalidMessage"
    class="fixed bottom-4 right-4 z-50 max-w-md rounded-md border border-destructive/30 bg-background px-4 py-3 text-sm text-destructive shadow-lg"
    role="alert"
    data-testid="workspace-draft-resume-error"
  >
    {{ invalidMessage }}
    <button type="button" class="ml-2 underline" @click="invalidMessage = null">Dismiss</button>
  </div>
  <CreateWorkspaceDialog
    v-if="createDraftId"
    :key="createDraftId"
    :resume-draft-id="createDraftId"
    hide-trigger
    @handoff="clearCreate"
    @created="clearCreate"
  />
  <EditWorkspaceDialog
    v-if="editWorkspace && editDraftId"
    v-model:open="editOpen"
    :workspace="editWorkspace"
    :resume-draft-id="editDraftId"
    hide-trigger
    @draft-error="(message) => notifications.error('Draft not restored', message)"
  />
</template>
