import { describe, expect, it } from 'vitest'
import type { HarnessPart } from '@opencuria/chat-core/harness'
import type { RenderBlock } from '@opencuria/chat-core/harnessBlocks'
import {
  messageBlockIdentity,
  messageBlockKey,
  renderBlockIdentity,
  renderBlockKey,
} from './harnessBlockKeys'

function part(id: string, type: HarnessPart['type'] = 'text'): HarnessPart {
  return { id, type, session_id: 'session-1', state: 'completed', title: '', output: '' }
}

const group: RenderBlock = { kind: 'group', parts: [part('a', 'tool'), part('b', 'tool')] }
const tool: RenderBlock = { kind: 'single', part: part('t', 'tool') }
const text: RenderBlock = { kind: 'text', part: part('x') }

describe('harness block keys', () => {
  it('keys blocks by their parts', () => {
    expect(renderBlockKey(group, 3)).toBe('group-a')
    expect(renderBlockKey({ kind: 'group', parts: [] }, 3)).toBe('group-3')
    expect(renderBlockKey(text, 0)).toBe('text-x')
  })

  it('keys a worked-for card by message, first part and trailing single part', () => {
    expect(messageBlockKey('m1', { kind: 'workedFor', blocks: [group, tool] }, 2)).toBe(
      'workedFor-m1-a-t',
    )
    expect(messageBlockKey('m1', { kind: 'workedFor', blocks: [tool, group] }, 2)).toBe(
      'workedFor-m1-t-2',
    )
    expect(messageBlockKey('m1', text, 5)).toBe('text-x')
  })

  it('shares one identity namespace for work rows', () => {
    expect(renderBlockIdentity(group)).toBe('work:a')
    expect(renderBlockIdentity(tool)).toBe('work:t')
    expect(renderBlockIdentity(text)).toBe('text:x')
    expect(messageBlockIdentity({ kind: 'workedFor', blocks: [tool, group] })).toBe('workedFor:t:b')
  })
})
