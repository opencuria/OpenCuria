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
  const focusComposer = vi.fn()
  return {
    focusComposer,
    actions: useChatQueueActions({ canPrompt: () => canPrompt, focusComposer }),
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  harness.activeSessionId = 's1'
})

describe('useChatQueueActions', () => {
  it.each([
    ['steer', 'withdrawSteer', 'withdrawSteer'],
    ['scheduled message', 'withdrawScheduled', 'withdrawScheduledMessage'],
  ] as const)('goes on in the composer after withdrawing a %s', async (_name, action, request) => {
    harness[request].mockResolvedValueOnce(true)
    const { actions, focusComposer } = setup()
    await actions[action]('m1')
    expect(harness[request]).toHaveBeenCalledWith('s1', 'm1')
    expect(focusComposer).toHaveBeenCalledTimes(1)

    // It was sent meanwhile, or the server did not let it go.
    harness[request].mockResolvedValueOnce(false)
    await actions[action]('m1')
    expect(focusComposer).toHaveBeenCalledTimes(1)
  })

  it('leaves the composer alone when the user moved to another chat meanwhile', async () => {
    harness.withdrawSteer.mockImplementation(() => {
      harness.activeSessionId = 's2'
      return Promise.resolve(true)
    })
    const { actions, focusComposer } = setup()
    await actions.withdrawSteer('steer-1')
    expect(focusComposer).not.toHaveBeenCalled()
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
