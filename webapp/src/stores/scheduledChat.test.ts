import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { toast } from 'vue-sonner'
import { formatSendTime } from '@opencuria/chat-core/sendLater'

import { buildScheduledTask } from '@opencuria/chat-core/scheduledTasks.fixtures'

import { createScheduledTask } from '@/services/scheduledTasks.api'
import { buildNewChatDraft } from './harness.fixtures'
import { scheduleNewChat } from './scheduledChat'
import { useScheduledTaskStore } from './scheduledTasks'

vi.mock('@/services/scheduledTasks.api', () => ({
  listScheduledTasks: vi.fn(),
  createScheduledTask: vi.fn(),
  updateScheduledTask: vi.fn(),
  deleteScheduledTask: vi.fn(),
}))
vi.mock('vue-sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
})

describe('scheduleNewChat', () => {
  it('creates a one-time task that starts the draft as a new chat', async () => {
    vi.mocked(createScheduledTask).mockResolvedValueOnce(buildScheduledTask({ id: 't1' }))
    const at = new Date(2026, 11, 24, 9, 30)
    const draft = buildNewChatDraft({ prompt: 'Review the release\nthoroughly', skillIds: ['s1'] })
    await expect(scheduleNewChat(draft, at)).resolves.toBe(true)
    expect(createScheduledTask).toHaveBeenCalledWith(
      expect.objectContaining({
        name: 'Review the release',
        workspace_id: 'ws-1',
        prompt: 'Review the release\nthoroughly',
        recurrence: 'once',
        skill_ids: ['s1'],
      }),
    )
    expect(useScheduledTaskStore().tasks.map((task) => task.id)).toEqual(['t1'])
    expect(toast.success).toHaveBeenCalledWith(
      'New chat scheduled',
      expect.objectContaining({ description: formatSendTime(at) }),
    )
  })

  it('gives the draft back after an error toast', async () => {
    vi.mocked(createScheduledTask).mockRejectedValueOnce(new Error('Time is in the past'))
    await expect(scheduleNewChat(buildNewChatDraft(), new Date())).resolves.toBe(false)
    expect(toast.error).toHaveBeenCalledWith(
      'Scheduling failed',
      expect.objectContaining({ description: 'Time is in the past' }),
    )
    vi.mocked(createScheduledTask).mockRejectedValueOnce(42)
    await expect(scheduleNewChat(buildNewChatDraft(), new Date())).resolves.toBe(false)
    expect(toast.error).toHaveBeenLastCalledWith(
      'Scheduling failed',
      expect.objectContaining({ description: 'Unknown error' }),
    )
  })
})
