import { ref, watch, type Ref } from 'vue'

import type { HarnessId } from '@opencuria/chat-core/harness'
import {
  nextDateAt,
  validateSchedule,
  type ScheduledTask,
  type ScheduledTaskInput,
} from '@opencuria/chat-core/scheduledTasks'
import {
  defaultScheduleDraft,
  onceScheduleError,
  scheduleDraftFromTask,
  schedulePayload,
  validateScheduleDraft,
  type ScheduleDraft,
} from '@opencuria/chat-core/scheduleDrafts'
import type { ScheduledTaskPrefill } from '@/stores/scheduledTasks'
import type { Workspace } from '@/types'

/** Editable fields of a scheduled task; the schedule is a draft. */
export interface ScheduledTaskForm {
  name: string
  workspace_id: string
  prompt: string
  mode: 'plan' | 'build'
  harness_id: HarnessId
  model: string
  reasoning_effort: string
  skill_ids: string[]
  schedule: ScheduleDraft
  timezone_name: string
  enabled: boolean
}

function blankForm(): ScheduledTaskForm {
  return {
    name: '',
    workspace_id: '',
    prompt: '',
    mode: 'build',
    harness_id: 'native',
    model: '',
    reasoning_effort: '',
    skill_ids: [],
    schedule: defaultScheduleDraft(),
    timezone_name: Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC',
    enabled: true,
  }
}

/**
 * Form of the scheduled task dialog: fields loaded from a task or a blank
 * prefilled one, dirty tracking against what was loaded, validation and the
 * request payload. Replacing the form moves its generation, so late saves
 * can tell, and resets the composer.
 */
export function useScheduledTaskForm(options: {
  /** Workspaces a task can run in. */
  workspaces: Ref<Workspace[]>
  isNew: Ref<boolean>
}) {
  const form = ref<ScheduledTaskForm>(blankForm())
  const errors = ref<Record<string, string>>({})
  const dirty = ref(false)
  const apiError = ref('')
  const composerResetKey = ref(0)
  let generation = 0
  let baseline = JSON.stringify(form.value)
  watch(
    form,
    () => {
      dirty.value = JSON.stringify(form.value) !== baseline
    },
    { deep: true },
  )

  /** The form is replaced: late saves are ignored and the composer resets. */
  function invalidate(): void {
    generation += 1
    composerResetKey.value = generation
  }

  function applyTask(task: ScheduledTask): void {
    invalidate()
    form.value = {
      name: task.name,
      workspace_id: task.workspace_id,
      prompt: task.prompt,
      mode: task.mode,
      harness_id: task.harness_id,
      model: task.model,
      reasoning_effort: task.reasoning_effort,
      skill_ids: [...task.skill_ids],
      schedule: scheduleDraftFromTask(task),
      timezone_name: task.timezone_name,
      enabled: task.enabled,
    }
    dirty.value = false
    errors.value = {}
    apiError.value = ''
    baseline = JSON.stringify(form.value)
  }

  function applyBlank(prefill: ScheduledTaskPrefill | null): void {
    invalidate()
    form.value = blankForm()
    const workspaces = options.workspaces.value
    if (workspaces.length === 1) form.value.workspace_id = workspaces[0]!.id
    if (prefill?.workspace_id) form.value.workspace_id = prefill.workspace_id
    if (prefill?.weekdays?.length) form.value.schedule.weekdays = [...prefill.weekdays]
    if (prefill?.times?.length) form.value.schedule.times = [...prefill.times]
    if (prefill?.timezone_name) form.value.timezone_name = prefill.timezone_name
    form.value.schedule.date =
      prefill?.date ?? nextDateAt(form.value.schedule.times[0]!, form.value.timezone_name)
    dirty.value = false
    errors.value = {}
    apiError.value = ''
    baseline = JSON.stringify(form.value)
  }

  /** A blank form for a task that is not available, with the reason. */
  function applyUnavailable(message: string): void {
    invalidate()
    form.value = blankForm()
    dirty.value = false
    errors.value = {}
    apiError.value = message
  }

  function updateSchedule<K extends keyof ScheduleDraft>(key: K, value: ScheduleDraft[K]): void {
    if (JSON.stringify(form.value.schedule[key]) === JSON.stringify(value)) return
    form.value.schedule[key] = value
    dirty.value = true
    apiError.value = ''
  }

  function updateTimezone(value: string): void {
    form.value.timezone_name = value
    dirty.value = true
  }

  function updateForm<K extends keyof ScheduledTaskForm>(
    key: K,
    value: ScheduledTaskForm[K],
  ): void {
    if (JSON.stringify(form.value[key]) === JSON.stringify(value)) return
    form.value[key] = value
    dirty.value = true
    apiError.value = ''
  }

  function validate(): boolean {
    const result = validateSchedule({ ...form.value, ...schedulePayload(form.value.schedule) })
    errors.value = { ...result.errors, ...validateScheduleDraft(form.value.schedule) }
    const timing = onceScheduleError(
      form.value.schedule,
      form.value.timezone_name,
      form.value.enabled,
      new Date(),
    )
    if (timing) errors.value.date = timing
    if (options.isNew.value && !form.value.workspace_id && options.workspaces.value.length === 0)
      errors.value.workspace_id = 'Create a workspace before scheduling a task.'
    return Object.keys(errors.value).length === 0
  }

  /** Request body of the form with trimmed name and prompt. */
  function payload(): ScheduledTaskInput {
    const { schedule, ...fields } = form.value
    return {
      ...fields,
      name: form.value.name.trim(),
      prompt: form.value.prompt.trim(),
      ...schedulePayload(schedule),
    }
  }

  return {
    form,
    errors,
    dirty,
    apiError,
    composerResetKey,
    generation: () => generation,
    invalidate,
    applyTask,
    applyBlank,
    applyUnavailable,
    updateSchedule,
    updateTimezone,
    updateForm,
    validate,
    payload,
  }
}
