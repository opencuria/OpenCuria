/**
 * The scheduled-task editor's composer: prompt and skills follow the task
 * form both ways, and a new reset key starts over for another task.
 */
import { watch } from 'vue'
import type { Ref } from 'vue'

/** The task form fields the composer edits. */
export interface ComposerTask {
  prompt: string
  skillIds: string[]
  /** File search and upload need a running workspace and an online runner. */
  filesAvailable: boolean
  promptError?: string | undefined
  /** A new value resets the composer for another task. */
  resetKey: string | number
}

export interface ComposerTaskSyncOptions {
  task: () => ComposerTask | undefined
  prompt: Ref<string>
  skillIds: Ref<string[]>
  /** Drop pending uploads, suggestions and the selection of the previous task. */
  reset(): void
  closeQuery(): void
  emitSkillIds(ids: string[]): void
}

export function useComposerTaskSync(options: ComposerTaskSyncOptions): void {
  const { prompt, skillIds } = options
  watch(
    () => options.task()?.prompt,
    (value) => {
      if (value === undefined || value === prompt.value) return
      options.closeQuery()
      prompt.value = value
    },
  )
  watch(
    () => options.task()?.resetKey,
    () => {
      const task = options.task()
      if (!task) return
      options.reset()
      skillIds.value = [...task.skillIds]
    },
  )
  watch(
    () => options.task()?.skillIds,
    (value) => {
      if (value && JSON.stringify(value) !== JSON.stringify(skillIds.value))
        skillIds.value = [...value]
    },
    { deep: true },
  )
  watch(skillIds, (ids) => {
    if (options.task()) options.emitSkillIds([...ids])
  })
}
