import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick, ref } from 'vue'
import type { Workspace } from '@opencuria/client/types/workspaces'
import { buildScheduledTask } from '@opencuria/chat-core/scheduledTasks.fixtures'
import { buildWorkspace } from '@opencuria/client/types/workspaces.fixtures'

import { useScheduledTaskForm } from './useScheduledTaskForm'

function setup(workspaces: Workspace[] = [buildWorkspace({ id: 'ws-1' })], isNew = true) {
  return useScheduledTaskForm({ workspaces: ref(workspaces), isNew: ref(isNew) })
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-12-07T08:00:00Z'))
})

afterEach(() => {
  vi.useRealTimers()
})

describe('useScheduledTaskForm', () => {
  it('loads a task clean and becomes dirty on a real edit only', async () => {
    const editor = setup()
    editor.applyTask(
      buildScheduledTask({ name: 'Nightly', skill_ids: ['k'], timezone_name: 'UTC' }),
    )
    await nextTick()
    expect(editor.form.value).toMatchObject({
      name: 'Nightly',
      skill_ids: ['k'],
      timezone_name: 'UTC',
    })
    expect(editor.dirty.value).toBe(false)
    editor.apiError.value = 'Rejected'
    editor.updateForm('name', 'Nightly')
    expect(editor.dirty.value).toBe(false)
    expect(editor.apiError.value).toBe('Rejected')
    editor.updateForm('name', 'Nightly report')
    expect(editor.dirty.value).toBe(true)
    expect(editor.apiError.value).toBe('')
  })

  it('starts a new task with the only workspace and the prefill', () => {
    const editor = setup()
    editor.applyBlank({ weekdays: [1, 3], times: ['18:30'], timezone_name: 'Europe/Berlin' })
    expect(editor.form.value).toMatchObject({
      workspace_id: 'ws-1',
      timezone_name: 'Europe/Berlin',
    })
    expect(editor.form.value.schedule).toMatchObject({ weekdays: [1, 3], times: ['18:30'] })
    expect(editor.form.value.schedule.date).toBe('2026-12-07')
    const several = setup([buildWorkspace({ id: 'a' }), buildWorkspace({ id: 'b' })])
    several.applyBlank({ workspace_id: 'b', date: '2027-01-02' })
    expect(several.form.value.workspace_id).toBe('b')
    expect(several.form.value.schedule.date).toBe('2027-01-02')
    const unchosen = setup([buildWorkspace({ id: 'a' }), buildWorkspace({ id: 'b' })])
    unchosen.applyBlank(null)
    expect(unchosen.form.value.workspace_id).toBe('')
  })

  it('moves the generation and resets the composer when the form is replaced', () => {
    const editor = setup()
    const before = editor.generation()
    editor.applyUnavailable()
    expect(editor.generation()).toBe(before + 1)
    expect(editor.composerResetKey.value).toBe(editor.generation())
    expect(editor.dirty.value).toBe(false)
  })

  it('validates fields, the schedule and a one-time run in the past', () => {
    const editor = setup([], true)
    editor.applyBlank(null)
    expect(editor.validate()).toBe(false)
    expect(editor.errors.value['workspace_id']).toBe('Create a workspace before scheduling a task.')
    expect(editor.errors.value['name']).toBeTruthy()

    const ready = setup()
    ready.applyBlank(null)
    ready.updateForm('name', 'Report')
    ready.updateForm('prompt', 'Summarise')
    ready.updateSchedule('times', ['07:00'])
    ready.updateTimezone('UTC')
    ready.updateSchedule('date', '2026-12-07')
    expect(ready.validate()).toBe(false)
    expect(ready.errors.value['date']).toBeTruthy()
    ready.updateSchedule('times', ['10:00'])
    expect(ready.validate()).toBe(true)
    expect(ready.errors.value).toEqual({})
  })

  it('builds the request with trimmed name and prompt and the schedule fields', () => {
    const editor = setup()
    editor.applyBlank(null)
    editor.updateForm('name', '  Report  ')
    editor.updateForm('prompt', '  Summarise  ')
    editor.updateTimezone('UTC')
    editor.updateSchedule('date', '2026-12-09')
    const payload = editor.payload()
    expect(payload).toMatchObject({
      name: 'Report',
      prompt: 'Summarise',
      workspace_id: 'ws-1',
      recurrence: 'once',
      run_date: '2026-12-09',
      local_time: '09:00',
    })
    expect('schedule' in payload).toBe(false)
  })
})
