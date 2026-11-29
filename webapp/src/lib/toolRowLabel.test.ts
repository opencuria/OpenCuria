import { describe, expect, it } from 'vitest'
import type { HarnessPart } from '@opencuria/chat-core/harness'
import { toolRowLabel } from './toolRowLabel'

function part(overrides: Partial<HarnessPart>): HarnessPart {
  return {
    id: 'p1',
    session_id: 's1',
    type: 'tool',
    state: 'completed',
    title: '',
    output: '',
    ...overrides,
  }
}

describe('toolRowLabel', () => {

  it('splits shell commands after the prompt marker', () => {
    expect(toolRowLabel(part({ tool: 'bash', title: '$ npm run test' }))).toEqual({
      verb: '$',
      object: 'npm run test',
      hint: '',
    })
  })

  it('splits file tools into base name and directory hint', () => {
    expect(toolRowLabel(part({ tool: 'read', title: 'Read src/components/App.vue' }))).toEqual({
      verb: 'Read',
      object: 'App.vue',
      hint: 'src/components',
    })
  })
})
