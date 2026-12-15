<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { Check, Loader2, Play, RefreshCw, Trash2 } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Tabs, TabsContent } from '@/components/ui/tabs'
import ScheduledTaskDialogHeader from '@/components/scheduled-tasks/ScheduledTaskDialogHeader.vue'
import ScheduledTaskRunList from '@/components/scheduled-tasks/ScheduledTaskRunList.vue'
import ScheduledTaskSchedule from '@/components/scheduled-tasks/ScheduledTaskSchedule.vue'
import ScheduledTaskWork from '@/components/scheduled-tasks/ScheduledTaskWork.vue'
import { useScheduledTaskForm } from '@/composables/scheduledTasks/useScheduledTaskForm'
import { useScheduledTaskRuns } from '@/composables/scheduledTasks/useScheduledTaskRuns'
import { runScheduledTaskNow } from '@/services/scheduledTasks.api'
import {
  isScheduleRunActive,
  scheduleRunWorkspaceId,
  type ScheduledTask,
  type ScheduledTaskRun,
} from '@opencuria/chat-core/scheduledTasks'
import { useWorkspaceStore } from '@/stores/workspaces'
import { useAuthStore } from '@/stores/auth'
import { useSkillStore } from '@/stores/skills'
import { useScheduledTaskStore } from '@/stores/scheduledTasks'
import { useNotificationStore } from '@/stores/notifications'
import { workspaceAllows } from '@opencuria/chat-core/workspaceAccess'

const props = defineProps<{ open: boolean }>()
const emit = defineEmits<{ 'update:open': [value: boolean] }>()
const router = useRouter()
const workspaceStore = useWorkspaceStore()
const authStore = useAuthStore()
const skillStore = useSkillStore()
const taskStore = useScheduledTaskStore()
const notifications = useNotificationStore()

const selectedId = ref<string | null>(taskStore.selectedTaskId)
const saving = ref(false)
const actionBusy = ref(false)
const deleting = ref(false)
const deleteOpen = ref(false)
const deleteError = ref('')
const discardOpen = ref(false)
const tab = ref<'settings' | 'runs'>('settings')
const uploading = ref(false)

const selectedTask = computed(
  () => taskStore.tasks.find((task) => task.id === selectedId.value) ?? null,
)
const isNew = computed(() => selectedId.value === null)
const taskUnavailable = computed(
  () => !isNew.value && (!selectedTask.value || selectedId.value === 'latest'),
)
const unavailableMessage = computed(
  () =>
    taskStore.loadError ||
    (selectedId.value === 'latest'
      ? 'No scheduled tasks are available.'
      : 'This task is no longer available.'),
)
/** Schedules run chats: the user's workspaces and those shared for use. */
const visibleWorkspaces = computed(() =>
  workspaceStore.workspaces.filter(
    (workspace) =>
      !['deleted', 'deleting', 'pending_deletion'].includes(workspace.status) &&
      workspaceAllows(workspace, 'use'),
  ),
)
const busy = computed(() => saving.value || uploading.value || actionBusy.value || deleting.value)

const {
  form,
  errors,
  dirty,
  apiError,
  composerResetKey,
  generation: formGeneration,
  invalidate: invalidateForm,
  applyTask,
  applyBlank,
  applyUnavailable,
  updateSchedule,
  updateTimezone,
  updateForm,
  validate,
  payload,
} = useScheduledTaskForm({ workspaces: visibleWorkspaces, isNew })
const {
  runs,
  loadingRuns,
  runsError,
  loadRuns,
  resetRuns,
  show: showRuns,
  hide: hideRuns,
} = useScheduledTaskRuns({ selectedId, tab, open: () => props.open })

let postDiscardAction: (() => void) | null = null
let disposed = false
let lastOrganizationId = authStore.activeOrganizationId

/** Still mounted and still in the organization a request started in. */
function sameOrganization(organizationId: string | null): boolean {
  return (
    !disposed &&
    organizationId === authStore.activeOrganizationId &&
    organizationId === lastOrganizationId
  )
}

function errorText(error: unknown, fallback: string): string {
  return error instanceof Error ? error.message : fallback
}

function syncSelection(): void {
  selectedId.value = taskStore.selectedTaskId
  resetRuns()
  if (selectedId.value && selectedTask.value) applyTask(selectedTask.value)
  else if (!selectedId.value) applyBlank(taskStore.newTaskPrefill)
  else applyUnavailable()
  tab.value = 'settings'
}
function openDialog(): void {
  syncSelection()
  if (taskStore.loadError) void taskStore.refresh(true).catch(() => undefined)
  else if (!taskStore.tasks.length && !taskStore.loading)
    void taskStore.refresh().catch(() => undefined)
}
function closeDialog(): void {
  if (busy.value) return
  emit('update:open', false)
  taskStore.closeDialog()
}
function requestClose(afterDiscard?: () => void): void {
  if (busy.value) return
  const action = typeof afterDiscard === 'function' ? afterDiscard : closeDialog
  if (dirty.value) {
    postDiscardAction = action
    discardOpen.value = true
  } else {
    action()
  }
}
function discardChanges(): void {
  if (busy.value) return
  discardOpen.value = false
  dirty.value = false
  const action = typeof postDiscardAction === 'function' ? postDiscardAction : closeDialog
  postDiscardAction = null
  action()
}
function showSaved(saved: ScheduledTask): void {
  selectedId.value = saved.id
  taskStore.selectedTaskId = saved.id
  applyTask(saved)
  notifications.success(
    'Schedule saved',
    saved.enabled ? `${saved.name} is ready to run.` : `${saved.name} is paused.`,
  )
}
async function save(): Promise<void> {
  if (busy.value || taskUnavailable.value || !validate()) return
  if (!dirty.value) return
  saving.value = true
  const generation = formGeneration()
  const organizationId = authStore.activeOrganizationId
  apiError.value = ''
  try {
    const saved = selectedId.value
      ? await taskStore.update(selectedId.value, payload())
      : await taskStore.create(payload())
    if (sameOrganization(organizationId) && generation === formGeneration()) showSaved(saved)
  } catch (error) {
    if (sameOrganization(organizationId)) apiError.value = errorText(error, 'Please try again.')
  } finally {
    saving.value = false
  }
}
function announceRun(run: ScheduledTaskRun): void {
  if (!isScheduleRunActive(run)) {
    notifications.error('Task could not run', run.error || 'The run was skipped.')
    return
  }
  notifications.info(
    'Run started',
    run.status === 'running' ? 'A new chat was created for this run.' : 'Your task is queued.',
  )
}
async function runNow(): Promise<void> {
  if (!selectedTask.value || dirty.value || busy.value || taskUnavailable.value) return
  actionBusy.value = true
  const id = selectedTask.value.id
  const organizationId = authStore.activeOrganizationId
  try {
    const run = await runScheduledTaskNow(id)
    if (!sameOrganization(organizationId)) return
    announceRun(run)
    if (tab.value === 'runs') void loadRuns(id)
  } catch (error) {
    if (sameOrganization(organizationId))
      notifications.error('Task could not run', errorText(error, 'Please try again.'))
  } finally {
    actionBusy.value = false
  }
}
async function confirmDelete(): Promise<void> {
  const task = selectedTask.value
  if (!task || deleting.value || busy.value) return
  deleting.value = true
  deleteError.value = ''
  const organizationId = authStore.activeOrganizationId
  try {
    await taskStore.remove(task.id)
    if (!sameOrganization(organizationId)) return
    deleteOpen.value = false
    notifications.success('Schedule deleted', `${task.name} was removed.`)
    emit('update:open', false)
    taskStore.closeDialog()
  } catch (error) {
    if (sameOrganization(organizationId))
      deleteError.value = errorText(error, 'Could not delete schedule.')
  } finally {
    deleting.value = false
  }
}
function openRunChat(run: ScheduledTaskRun): void {
  const sessionId = run.session_id
  if (!sessionId || busy.value) return
  const workspaceId = scheduleRunWorkspaceId(run, selectedTask.value ?? form.value)
  const path = `/workspaces/${workspaceId}?session=${encodeURIComponent(sessionId)}`
  requestClose(() => {
    void navigateAfterClose(path)
  })
}
async function navigateAfterClose(path: string): Promise<void> {
  closeDialog()
  await nextTick()
  await router.push(path)
}

watch(
  () => taskStore.selectedTaskId,
  () => {
    if (props.open) syncSelection()
  },
)
watch(selectedTask, (task) => {
  if (!props.open || task?.id !== selectedId.value || dirty.value) return
  if (!form.value.workspace_id || taskUnavailable.value) applyTask(task)
})
watch(
  () => authStore.activeOrganizationId,
  (id) => {
    lastOrganizationId = id
    syncSelection()
  },
)
watch(
  () => props.open,
  (open) => {
    if (open) {
      openDialog()
      showRuns()
    } else {
      hideRuns()
      invalidateForm()
      uploading.value = false
    }
  },
  { immediate: true },
)
onUnmounted(() => {
  disposed = true
  invalidateForm()
})
onMounted(async () => {
  if (props.open) openDialog()
  const jobs: Promise<unknown>[] = []
  if (!workspaceStore.workspaces.length) jobs.push(workspaceStore.fetchWorkspaces())
  if (!skillStore.skills.length) jobs.push(skillStore.fetchSkills())
  await Promise.all(jobs)
})
</script>

<template>
  <Dialog
    :open="props.open"
    @update:open="
      (open) => {
        if (open) emit('update:open', true)
        else requestClose()
      }
    "
  >
    <DialogContent
      :show-close-button="false"
      class="flex max-h-[min(54rem,calc(100dvh-2rem))] w-[calc(100%-2rem)] max-w-[40rem] flex-col gap-0 overflow-hidden rounded-xl p-0 sm:max-w-[40rem]"
      data-testid="scheduled-task-dialog"
    >
      <Tabs
        :model-value="tab"
        class="flex min-h-0 flex-1 flex-col"
        @update:model-value="tab = $event as 'settings' | 'runs'"
        @keydown.esc.stop.prevent="requestClose()"
      >
        <ScheduledTaskDialogHeader
          :title="isNew ? 'New scheduled task' : form.name || 'Task settings'"
          :is-new="isNew"
          :busy="busy"
          @delete="((deleteError = ''), (deleteOpen = true))"
          @close="requestClose()"
          @update:tab="tab = $event"
        />

        <TabsContent
          value="settings"
          class="flex min-h-0 flex-1 flex-col overflow-hidden"
          data-testid="task-settings-panel"
        >
          <div
            class="min-h-0 flex-1 overflow-y-auto px-4 py-4 sm:px-6"
            :inert="busy"
            :aria-busy="busy"
          >
            <div
              v-if="taskUnavailable"
              class="flex items-center justify-between gap-3 py-5 text-sm text-muted-foreground"
              role="alert"
              data-testid="task-unavailable"
            >
              <span>{{ unavailableMessage }}</span>
              <Button
                variant="outline"
                size="sm"
                @click="
                  taskStore
                    .refresh(true)
                    .then(() => {
                      if (selectedTask) applyTask(selectedTask)
                    })
                    .catch(() => undefined)
                "
                ><RefreshCw class="mr-1.5 size-3.5" />Retry</Button
              >
            </div>
            <div v-else class="space-y-4">
              <ScheduledTaskWork
                :form="form"
                :errors="errors"
                :workspaces="visibleWorkspaces"
                :skills="skillStore.skills"
                :busy="busy"
                :reset-key="composerResetKey"
                @update="updateForm"
                @uploading="uploading = $event"
              />

              <ScheduledTaskSchedule
                :schedule="form.schedule"
                :timezone="form.timezone_name"
                :enabled="form.enabled"
                :errors="errors"
                :busy="busy"
                :next-run-at="!dirty && selectedTask?.enabled ? selectedTask.next_run_at : null"
                @update="updateSchedule"
                @update:timezone="updateTimezone"
                @update:enabled="updateForm('enabled', $event)"
              />
            </div>
          </div>
          <p
            v-if="apiError && !taskUnavailable"
            class="border-t border-border px-4 py-2 text-sm text-destructive sm:px-6"
            role="alert"
            data-testid="task-save-error"
          >
            {{ apiError }}
          </p>
          <DialogFooter
            class="!flex !flex-row !items-center !justify-between gap-2 border-t border-border px-4 py-3 sm:px-6"
          >
            <Button
              v-if="!isNew"
              variant="ghost"
              size="sm"
              class="h-9 rounded-lg px-2 text-xs"
              :disabled="taskUnavailable || dirty || busy"
              data-testid="run-now"
              @click="runNow"
              ><Play class="mr-1.5 size-3.5" />Run now</Button
            ><span v-else />
            <div class="flex shrink-0 gap-2">
              <Button
                variant="outline"
                size="sm"
                class="h-9 rounded-lg"
                :disabled="busy"
                data-testid="cancel-task"
                @click="requestClose()"
                >Cancel</Button
              ><Button
                size="sm"
                class="h-9 rounded-lg"
                :disabled="taskUnavailable || busy || !dirty"
                data-testid="save-task"
                @click="save"
                ><Loader2 v-if="saving" class="mr-1.5 size-3.5 animate-spin" /><Check
                  v-else
                  class="mr-1.5 size-3.5"
                />{{ isNew ? 'Create task' : 'Save' }}</Button
              >
            </div>
          </DialogFooter>
        </TabsContent>

        <TabsContent
          v-if="!isNew"
          value="runs"
          class="flex min-h-0 flex-1 flex-col overflow-hidden"
          data-testid="task-runs-panel"
        >
          <div class="min-h-0 flex-1 overflow-y-auto px-4 py-4 sm:px-6">
            <ScheduledTaskRunList
              :runs="runs"
              :loading="loadingRuns"
              :error="runsError"
              @retry="selectedId && loadRuns(selectedId)"
              @open="openRunChat"
            />
          </div>
          <DialogFooter
            class="!flex !flex-row !items-center !justify-end gap-2 border-t border-border px-4 py-3 sm:px-6"
            ><Button
              variant="outline"
              size="sm"
              class="h-9 rounded-lg"
              :disabled="taskUnavailable || dirty || busy"
              @click="runNow"
              ><Play class="mr-1.5 size-3.5" />Run now</Button
            ></DialogFooter
          >
        </TabsContent>
      </Tabs>
    </DialogContent>
  </Dialog>

  <Dialog
    :open="discardOpen"
    @update:open="
      (open) => {
        if (!open) {
          discardOpen = false
          postDiscardAction = null
        }
      }
    "
    ><DialogContent class="max-w-sm"
      ><DialogHeader
        ><DialogTitle>Discard unsaved changes?</DialogTitle
        ><DialogDescription
          >Your changes to this scheduled task will be lost.</DialogDescription
        ></DialogHeader
      ><DialogFooter
        ><Button
          variant="outline"
          :disabled="busy"
          data-testid="keep-editing"
          @click="((discardOpen = false), (postDiscardAction = null))"
          >Keep editing</Button
        ><Button
          variant="destructive"
          :disabled="busy"
          data-testid="discard-changes"
          @click="discardChanges"
          >Discard changes</Button
        ></DialogFooter
      ></DialogContent
    ></Dialog
  >
  <Dialog
    :open="deleteOpen"
    @update:open="
      (open) => {
        if (!open) deleteOpen = false
      }
    "
    ><DialogContent class="max-w-sm"
      ><DialogHeader
        ><DialogTitle>Delete this task?</DialogTitle
        ><DialogDescription
          ><strong>{{ selectedTask?.name }}</strong> will be permanently deleted. Existing chats and
          run history are not removed.</DialogDescription
        ></DialogHeader
      >
      <p
        v-if="deleteError"
        class="text-sm text-destructive"
        role="alert"
        data-testid="delete-task-error"
      >
        {{ deleteError }}
      </p>
      <DialogFooter
        ><Button variant="outline" :disabled="deleting" @click="deleteOpen = false">Cancel</Button
        ><Button
          variant="destructive"
          :disabled="deleting"
          data-testid="confirm-delete"
          @click="confirmDelete"
          ><Loader2 v-if="deleting" class="mr-2 size-4 animate-spin" /><Trash2
            v-else
            class="mr-2 size-4"
          />Delete task</Button
        ></DialogFooter
      ></DialogContent
    ></Dialog
  >
</template>
