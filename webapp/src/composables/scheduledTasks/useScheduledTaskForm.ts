import { ref, watch, type Ref } from 'vue'

import type { HarnessId } from '@opencuria/chat-core/harness'
import { randomUuidV4 } from '@opencuria/chat-core/platformRandom'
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
  /** Saving a new task again after an answer got lost means the same task. */
  client_message_id?: string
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

/** The first default schedule time; a blank draft always lists it. */
const DEFAULT_TIME = '09:00'

function blankForm(): ScheduledTaskForm {
  return {
    client_message_id: randomUuidV4(),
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

/** Fields of a loaded task. */
function taskForm(task: ScheduledTask): ScheduledTaskForm {
  return {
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
}

/** Copy what a prefill names (workspace, weekdays, times, zone) into a blank form. */
function applyPrefill(next: ScheduledTaskForm, prefill: ScheduledTaskPrefill): void {
  if (prefill.workspace_id) next.workspace_id = prefill.workspace_id
  if (prefill.weekdays?.length) next.schedule.weekdays = [...prefill.weekdays]
  if (prefill.times?.length) next.schedule.times = [...prefill.times]
  if (prefill.timezone_name) next.timezone_name = prefill.timezone_name
}

/** A blank form: the only workspace preselected, the prefill applied, the next run dated. */
function prefilledForm(
  workspaces: Workspace[],
  prefill: ScheduledTaskPrefill | null,
): ScheduledTaskForm {
  const next = blankForm()
  const [only] = workspaces
  if (workspaces.length === 1 && only) next.workspace_id = only.id
  if (prefill) applyPrefill(next, prefill)
  const firstTime = next.schedule.times[0] ?? DEFAULT_TIME
  next.schedule.date = prefill?.date ?? nextDateAt(firstTime, next.timezone_name)
  return next
}

/** Validation errors of a form by field ('date' for a one-time run in the past). */
function formErrors(
  form: ScheduledTaskForm,
  context: { isNew: boolean; workspaceCount: number },
): Record<string, string> {
  const result = validateSchedule({ ...form, ...schedulePayload(form.schedule) })
  const errors: Record<string, string> = {
    ...result.errors,
    ...validateScheduleDraft(form.schedule),
  }
  const timing = onceScheduleError(form.schedule, form.timezone_name, form.enabled, new Date())
  if (timing) errors['date'] = timing
  if (context.isNew && !form.workspace_id && context.workspaceCount === 0)
    errors['workspace_id'] = 'Create a workspace before scheduling a task.'
  return errors
}

/** Request body of the form with trimmed name and prompt. */
function formPayload(form: ScheduledTaskForm): ScheduledTaskInput {
  const { schedule, ...fields } = form
  return {
    ...fields,
    name: form.name.trim(),
    prompt: form.prompt.trim(),
    ...schedulePayload(schedule),
  }
}

/** Dirty while the form differs from what was last loaded (`rebase`). */
function trackDirty(form: Ref<ScheduledTaskForm>) {
  const dirty = ref(false)
  const loaded = { baseline: JSON.stringify(form.value) }
  watch(
    form,
    () => {
      dirty.value = JSON.stringify(form.value) !== loaded.baseline
    },
    { deep: true },
  )
  return {
    dirty,
    rebase: (next: ScheduledTaskForm): void => {
      dirty.value = false
      loaded.baseline = JSON.stringify(next)
    },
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
  const { dirty, rebase } = trackDirty(form)
  /** Reason the server rejected the last save; cleared by the next edit. */
  const apiError = ref('')
  const composerResetKey = ref(0)
  let generation = 0

  /** The form is replaced: late saves are ignored and the composer resets. */
  function invalidate(): void {
    generation += 1
    composerResetKey.value = generation
  }

  /** Replace the form with what was loaded; it stays clean until edited. */
  function load(next: ScheduledTaskForm): void {
    invalidate()
    form.value = next
    rebase(next)
    errors.value = {}
    apiError.value = ''
  }

  /** An edit makes the form dirty and clears the last save's rejection. */
  function markEdited(): void {
    dirty.value = true
    apiError.value = ''
  }

  function updateSchedule<K extends keyof ScheduleDraft>(key: K, value: ScheduleDraft[K]): void {
    if (JSON.stringify(form.value.schedule[key]) === JSON.stringify(value)) return
    form.value.schedule[key] = value
    markEdited()
  }

  function updateTimezone(value: string): void {
    form.value.timezone_name = value
    markEdited()
  }

  function updateForm<K extends keyof ScheduledTaskForm>(
    key: K,
    value: ScheduledTaskForm[K],
  ): void {
    if (JSON.stringify(form.value[key]) === JSON.stringify(value)) return
    form.value[key] = value
    markEdited()
  }

  function validate(): boolean {
    errors.value = formErrors(form.value, {
      isNew: options.isNew.value,
      workspaceCount: options.workspaces.value.length,
    })
    return Object.keys(errors.value).length === 0
  }

  return {
    form,
    errors,
    dirty,
    apiError,
    composerResetKey,
    generation: () => generation,
    invalidate,
    applyTask: (task: ScheduledTask): void => {
      load(taskForm(task))
    },
    applyBlank: (prefill: ScheduledTaskPrefill | null): void => {
      load(prefilledForm(options.workspaces.value, prefill))
    },
    /** A clean blank form for a task that is not available. */
    applyUnavailable: (): void => {
      load(blankForm())
    },
    updateSchedule,
    updateTimezone,
    updateForm,
    validate,
    payload: (): ScheduledTaskInput => formPayload(form.value),
  }
}
