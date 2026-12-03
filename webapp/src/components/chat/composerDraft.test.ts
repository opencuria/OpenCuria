import { describe, expect, it } from 'vitest'
import { newChatDraft } from './composerDraft'

describe('newChatDraft', () => {
  it('names the effort as the reasoning effort of the scheduled chat', () => {
    expect(
      newChatDraft('ws-1', {
        prompt: 'Check CI',
        mode: 'plan',
        model: 'm',
        skillIds: ['skill-1'],
        effort: 'high',
        harnessId: 'native',
      }),
    ).toEqual({
      workspaceId: 'ws-1',
      prompt: 'Check CI',
      mode: 'plan',
      model: 'm',
      skillIds: ['skill-1'],
      reasoningEffort: 'high',
      harnessId: 'native',
    })
  })
})
