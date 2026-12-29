import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { toast } from 'vue-sonner'
import { formatSendTime } from '@opencuria/chat-core/sendLater'
import { newChatOf } from '@opencuria/chat-core/unsentMessages'
import { ApiRequestError } from '@opencuria/client/api'
import { ConnectionError } from '@opencuria/client/connection'

import { buildScheduledTask } from '@opencuria/chat-core/scheduledTasks.fixtures'

import { createScheduledTask } from '@/services/scheduledTasks.api'
import { buildNewChatDraft } from './harness.fixtures'
import { scheduleNewChat } from './scheduledChat'
import { useScheduledTaskStore } from './scheduledTasks'
import { useUnsentMessageStore } from './unsentMessages'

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
      expect.objectContaining({
        description: 'Your message could not be sent. Please try again.',
      }),
    )
  })

  it('is the same chat when it is scheduled again after a lost answer', async () => {
    const draft = buildNewChatDraft()
    const unsent = useUnsentMessageStore()
    vi.mocked(createScheduledTask).mockRejectedValueOnce(new ConnectionError())
    await expect(scheduleNewChat(draft, new Date())).resolves.toBe(false)
    expect(unsent.takeBack(newChatOf('ws-1')).text).toBe('hello')

    vi.mocked(createScheduledTask).mockRejectedValueOnce(
      new ApiRequestError(409, 'The message was sent.', 'message_already_sent'),
    )
    await expect(scheduleNewChat(draft, new Date())).resolves.toBe(true)
    expect(toast.info).toHaveBeenCalledWith('The chat has started already.', expect.anything())
    expect(unsent.takeBack(newChatOf('ws-1')).text).toBe('')
    const ids = vi.mocked(createScheduledTask).mock.calls.map(([input]) => input.client_message_id)
    expect(ids).toEqual([expect.any(String), ids[0]])
  })
})
