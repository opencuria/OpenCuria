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
import type { Workspace } from '@opencuria/client/types/workspaces'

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
  /** Reason the server rejected the last save; cleared by the next edit. */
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

  /** Replace the form with what was loaded; it stays clean until edited. */
  function load(next: ScheduledTaskForm): void {
    invalidate()
    form.value = next
    dirty.value = false
    errors.value = {}
    apiError.value = ''
    baseline = JSON.stringify(next)
  }

  function applyTask(task: ScheduledTask): void {
    load({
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
    })
  }

  function applyBlank(prefill: ScheduledTaskPrefill | null): void {
    const next = blankForm()
    const workspaces = options.workspaces.value
    if (workspaces.length === 1) next.workspace_id = workspaces[0]!.id
    if (prefill?.workspace_id) next.workspace_id = prefill.workspace_id
    if (prefill?.weekdays?.length) next.schedule.weekdays = [...prefill.weekdays]
    if (prefill?.times?.length) next.schedule.times = [...prefill.times]
    if (prefill?.timezone_name) next.timezone_name = prefill.timezone_name
    next.schedule.date = prefill?.date ?? nextDateAt(next.schedule.times[0]!, next.timezone_name)
    load(next)
  }

  /** A clean blank form for a task that is not available. */
  function applyUnavailable(): void {
    load(blankForm())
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
    apiError.value = ''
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
    if (timing) errors.value['date'] = timing
    if (options.isNew.value && !form.value.workspace_id && options.workspaces.value.length === 0)
      errors.value['workspace_id'] = 'Create a workspace before scheduling a task.'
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
