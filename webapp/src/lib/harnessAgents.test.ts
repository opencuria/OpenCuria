import { describe, expect, it } from 'vitest'
import { agentDisplayName } from '@opencuria/chat-core/harnessAgents'

describe('harnessAgents', () => {
  it('labels agents', () => {
    expect(agentDisplayName('build')).toBe('Build')
    expect(agentDisplayName('computeruse')).toBe('Computer Use')
    expect(agentDisplayName('mystery')).toBe('mystery')
  })
})
