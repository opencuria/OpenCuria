import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'
import { nextTick, ref } from 'vue'
import { buildScheduledTaskRun } from '@opencuria/chat-core/scheduledTasks.fixtures'

import { listScheduledTaskRuns } from '@/services/scheduledTasks.api'
import { mountComposable } from '../composableHost.fixtures'
import { useScheduledTaskRuns } from './useScheduledTaskRuns'

vi.mock('@/services/scheduledTasks.api', () => ({ listScheduledTaskRuns: vi.fn() }))

function setup(initialTab: 'settings' | 'runs' = 'runs') {
  const selectedId = ref<string | null>('task-1')
  const tab = ref<'settings' | 'runs'>(initialTab)
  const open = ref(true)
  const { result, wrapper } = mountComposable(() =>
    useScheduledTaskRuns({ selectedId, tab, open: () => open.value }),
  )
  return { result, wrapper, selectedId, tab, open }
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.mocked(listScheduledTaskRuns).mockReset()
  vi.mocked(listScheduledTaskRuns).mockResolvedValue([buildScheduledTaskRun({ id: 'r1' })])
})

afterEach(() => {
  vi.useRealTimers()
})

describe('useScheduledTaskRuns', () => {
  it('loads the history when the dialog opens on the Runs tab', async () => {
    const { result } = setup()
    result.show()
    expect(result.loadingRuns.value).toBe(true)
    await flushPromises()
    expect(listScheduledTaskRuns).toHaveBeenCalledWith('task-1')
    expect(result.runs.value.map((run) => run.id)).toEqual(['r1'])
    expect(result.loadingRuns.value).toBe(false)
  })

  it('loads when the user switches to the Runs tab', async () => {
    const { result, tab } = setup('settings')
    result.show()
    await flushPromises()
    expect(listScheduledTaskRuns).not.toHaveBeenCalled()
    tab.value = 'runs'
    await nextTick()
    await flushPromises()
    expect(listScheduledTaskRuns).toHaveBeenCalledTimes(1)
  })

  it('polls only while a run is active', async () => {
    vi.mocked(listScheduledTaskRuns).mockResolvedValue([
      buildScheduledTaskRun({ id: 'r1', status: 'running' }),
    ])
    const { result } = setup()
    result.show()
    await flushPromises()
    const calls = vi.mocked(listScheduledTaskRuns).mock.calls.length
    await vi.advanceTimersByTimeAsync(10_000)
    expect(vi.mocked(listScheduledTaskRuns).mock.calls.length).toBeGreaterThan(calls)
    vi.mocked(listScheduledTaskRuns).mockResolvedValue([buildScheduledTaskRun({ id: 'r1' })])
    await vi.advanceTimersByTimeAsync(10_000)
    const settled = vi.mocked(listScheduledTaskRuns).mock.calls.length
    await vi.advanceTimersByTimeAsync(30_000)
    expect(vi.mocked(listScheduledTaskRuns).mock.calls.length).toBe(settled)
  })

  it('shows a failure and drops answers for another selection or a closed dialog', async () => {
    vi.mocked(listScheduledTaskRuns).mockRejectedValueOnce(new Error('Forbidden'))
    const { result, selectedId } = setup()
    await result.loadRuns('task-1')
    expect(result.runsError.value).toBe('Forbidden')
    expect(result.runs.value).toEqual([])

    let answer!: (runs: ReturnType<typeof buildScheduledTaskRun>[]) => void
    vi.mocked(listScheduledTaskRuns).mockReturnValueOnce(
      new Promise((resolve) => (answer = resolve)),
    )
    const pending = result.loadRuns('task-1')
    result.resetRuns()
    answer([buildScheduledTaskRun({ id: 'stale' })])
    await pending
    expect(result.runs.value).toEqual([])
    selectedId.value = 'task-2'

    vi.mocked(listScheduledTaskRuns).mockReturnValueOnce(
      new Promise((resolve) => (answer = resolve)),
    )
    const hidden = result.loadRuns('task-2')
    result.hide()
    expect(result.loadingRuns.value).toBe(false)
    answer([buildScheduledTaskRun({ id: 'late' })])
    await hidden
    expect(result.runs.value).toEqual([])
  })
})
