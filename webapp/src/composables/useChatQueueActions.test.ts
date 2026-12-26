import { beforeEach, describe, expect, it, vi } from 'vitest'
import { reactive } from 'vue'

import { useChatQueueActions } from './useChatQueueActions'

const harness = reactive({
  activeSessionId: null as string | null,
  withdrawSteer: vi.fn(),
  sendScheduledMessageNow: vi.fn(() => Promise.resolve()),
  withdrawScheduledMessage: vi.fn(),
  rescheduleMessage: vi.fn(() => Promise.resolve()),
})
vi.mock('@/stores/harness', () => ({ useHarnessStore: () => harness }))

function setup(canPrompt = true) {
  const restore = vi.fn()
  return { restore, actions: useChatQueueActions({ canPrompt: () => canPrompt, restore }) }
}

beforeEach(() => {
  vi.clearAllMocks()
  harness.activeSessionId = 's1'
})

describe('useChatQueueActions', () => {
  it('puts a withdrawn steer back into the composer with its skills', async () => {
    harness.withdrawSteer.mockResolvedValue({ content: 'Also fix lint', skill_ids: ['k'] })
    const { actions, restore } = setup()
    await actions.withdrawSteer('steer-1')
    expect(harness.withdrawSteer).toHaveBeenCalledWith('s1', 'steer-1')
    expect(restore).toHaveBeenCalledWith('Also fix lint', {
      append: true,
      focus: true,
      skillIds: ['k'],
    })
  })

  it('restores a withdrawn scheduled message with its skills', async () => {
    harness.withdrawScheduledMessage.mockResolvedValue({ content: 'Later', skillIds: ['k'] })
    const { actions, restore } = setup()
    await actions.withdrawScheduled('m1')
    expect(restore).toHaveBeenCalledWith('Later', { append: true, focus: true, skillIds: ['k'] })
  })

  it('drops restored text when the user moved to another chat meanwhile', async () => {
    harness.withdrawSteer.mockImplementation(() => {
      harness.activeSessionId = 's2'
      return Promise.resolve({ content: 'text', skill_ids: [] })
    })
    const { actions, restore } = setup()
    await actions.withdrawSteer('steer-1')
    expect(restore).not.toHaveBeenCalled()
  })

  it('sends and reschedules scheduled messages of the open chat', async () => {
    const { actions } = setup()
    const at = new Date('2026-12-08T09:00:00Z')
    await actions.sendScheduled('m1')
    await actions.rescheduleScheduled('m2', at)
    expect(harness.sendScheduledMessageNow).toHaveBeenCalledWith('s1', 'm1')
    expect(harness.rescheduleMessage).toHaveBeenCalledWith('s1', 'm2', at)
  })

  it('does nothing while the workspace takes no prompts or no chat is open', async () => {
    const { actions } = setup(false)
    await actions.withdrawSteer('steer-1')
    await actions.sendScheduled('m1')
    await actions.withdrawScheduled('m1')
    await actions.rescheduleScheduled('m1', new Date())
    harness.activeSessionId = null
    await setup().actions.sendScheduled('m1')
    expect(harness.withdrawSteer).not.toHaveBeenCalled()
    expect(harness.sendScheduledMessageNow).not.toHaveBeenCalled()
    expect(harness.withdrawScheduledMessage).not.toHaveBeenCalled()
    expect(harness.rescheduleMessage).not.toHaveBeenCalled()
  })
})
