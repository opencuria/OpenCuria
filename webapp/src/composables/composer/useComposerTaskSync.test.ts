import { describe, expect, it, vi } from 'vitest'
import { nextTick, ref } from 'vue'
import { useComposerTaskSync } from './useComposerTaskSync'
import type { ComposerTask } from './useComposerTaskSync'

function setup(initial: ComposerTask | undefined) {
  const task = ref<ComposerTask | undefined>(initial)
  const prompt = ref(initial?.prompt ?? '')
  const skillIds = ref<string[]>(initial ? [...initial.skillIds] : [])
  const reset = vi.fn()
  const closeQuery = vi.fn()
  const emitSkillIds = vi.fn()
  useComposerTaskSync({
    task: () => task.value,
    prompt,
    skillIds,
    reset,
    closeQuery,
    emitSkillIds,
  })
  return { task, prompt, skillIds, reset, closeQuery, emitSkillIds }
}

const taskForm: ComposerTask = {
  prompt: 'Nightly report',
  skillIds: ['review'],
  filesAvailable: true,
  resetKey: 1,
}

describe('useComposerTaskSync', () => {
  it('takes prompt and skills from the form and reports picked skills back', async () => {
    const sync = setup(taskForm)
    sync.task.value = { ...taskForm, prompt: 'Weekly report', skillIds: ['review', 'deploy'] }
    await nextTick()
    expect(sync.closeQuery).toHaveBeenCalledOnce()
    expect(sync.prompt.value).toBe('Weekly report')
    expect(sync.skillIds.value).toEqual(['review', 'deploy'])

    sync.skillIds.value = ['deploy']
    await nextTick()
    expect(sync.emitSkillIds).toHaveBeenLastCalledWith(['deploy'])
  })

  it('starts over when the reset key changes', async () => {
    const sync = setup(taskForm)
    sync.skillIds.value = []
    sync.task.value = { ...taskForm, resetKey: 2 }
    await nextTick()
    expect(sync.reset).toHaveBeenCalledOnce()
    expect(sync.skillIds.value).toEqual(['review'])
  })

  it('leaves a chat composer alone', async () => {
    const sync = setup(undefined)
    sync.skillIds.value = ['review']
    await nextTick()
    expect(sync.emitSkillIds).not.toHaveBeenCalled()
    expect(sync.reset).not.toHaveBeenCalled()
  })
})
