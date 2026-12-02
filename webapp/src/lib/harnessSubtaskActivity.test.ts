import { describe, expect, it } from 'vitest'

import type { HarnessMessage, HarnessPart, HarnessSession } from '@opencuria/chat-core/harness'
import {
  collectAncestorSessions,
  collectDescendantSessionIds,
  collectRunningChildSessionIds,
  hasRunningToolOrSubtask,
  isTaskToolPart,
  latestRunningChildTool,
} from '@opencuria/chat-core/harnessSubtaskActivity'

function makePart(overrides: Partial<HarnessPart> = {}): HarnessPart {
  return {
    id: 'part-1',
    session_id: 'session-1',
    type: 'tool',
    state: 'running',
    title: '',
    output: '',
    ...overrides,
  }
}

function makeMessage(parts: HarnessPart[]): HarnessMessage {
  return {
    id: 'msg-1',
    session_id: 'session-child',
    role: 'assistant',
    content: '',
    parts,
  }
}

function makeSession(overrides: Partial<HarnessSession> = {}): HarnessSession {
  return {
    summary: '',
    reasoning_effort: '',
    skill_ids: [],
    unread: false,
    manual_unread: false,
    needs_attention: false,
    attention_kind: '',
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    id: 'session-1',
    workspace_id: 'ws-1',
    harness_id: 'native',
    parent_id: null,
    title: 'Chat',
    mode: 'build',
    agent_name: 'build',
    model: 'm',
    status: 'idle',
    cost: 0,
    tokens: {},
    ...overrides,
  }
}

describe('collectAncestorSessions', () => {
  it('walks from child to root', () => {
    const sessions = [
      makeSession({ id: 'root', parent_id: null }),
      makeSession({ id: 'child', parent_id: 'root' }),
    ]
    expect(collectAncestorSessions('child', sessions).map((s) => s.id)).toEqual(['root', 'child'])
  })

  it('is cycle-safe', () => {
    const sessions = [
      makeSession({ id: 'a', parent_id: 'b' }),
      makeSession({ id: 'b', parent_id: 'a' }),
    ]
    expect(collectAncestorSessions('a', sessions).map((s) => s.id)).toEqual(['b', 'a'])
  })
})

describe('collectDescendantSessionIds', () => {
  it('includes the root, children, and nested descendants', () => {
    const sessions = [
      makeSession({ id: 'root', parent_id: null }),
      makeSession({ id: 'child-a', parent_id: 'root' }),
      makeSession({ id: 'child-b', parent_id: 'root' }),
      makeSession({ id: 'grand', parent_id: 'child-a' }),
      makeSession({ id: 'other', parent_id: null }),
      makeSession({ id: 'other-child', parent_id: 'other' }),
    ]
    expect(collectDescendantSessionIds('root', sessions)).toEqual([
      'root',
      'child-a',
      'child-b',
      'grand',
    ])
    expect(collectDescendantSessionIds('child-a', sessions)).toEqual(['child-a', 'grand'])
  })
})

describe('isTaskToolPart', () => {
  it('detects task tools by name, input, or Subagent title', () => {
    expect(isTaskToolPart(makePart({ tool: 'task' }))).toBe(true)
    expect(isTaskToolPart(makePart({ tool: 'read' }))).toBe(false)
    expect(isTaskToolPart(makePart({ tool: undefined, input: { tool: 'task' } }))).toBe(true)
    expect(isTaskToolPart(makePart({ tool: 'read', title: 'Subagent: find renderer' }))).toBe(true)
    expect(isTaskToolPart(makePart({ type: 'subtask' }))).toBe(false)
  })
})

describe('latestRunningChildTool', () => {
  it('ignores reasoning and completed tools', () => {
    const messages = [
      makeMessage([
        makePart({
          id: 'r1',
          type: 'reasoning',
          state: 'running',
          title: '',
        }),
        makePart({
          id: 'done',
          type: 'tool',
          state: 'completed',
          title: 'Read a.ts',
        }),
      ]),
    ]
    expect(latestRunningChildTool(messages)).toBeNull()
  })
})

describe('hasRunningToolOrSubtask', () => {
  it('treats running tools and subtasks as active work', () => {
    expect(hasRunningToolOrSubtask([makePart({ type: 'tool', state: 'running' })])).toBe(true)
    expect(hasRunningToolOrSubtask([makePart({ type: 'subtask', state: 'running' })])).toBe(true)
    expect(hasRunningToolOrSubtask([makePart({ type: 'reasoning', state: 'running' })])).toBe(false)
    expect(hasRunningToolOrSubtask([makePart({ type: 'tool', state: 'completed' })])).toBe(false)
  })
})

describe('collectRunningChildSessionIds', () => {
  it('collects unique child ids from running subtasks', () => {
    const messages = [
      makeMessage([
        makePart({
          type: 'subtask',
          state: 'running',
          meta: { child_session_id: 'child-a' },
        }),
        makePart({
          type: 'subtask',
          state: 'completed',
          meta: { child_session_id: 'child-done' },
        }),
        makePart({
          type: 'subtask',
          state: 'running',
          meta: { child_session_id: 'child-a' },
        }),
        makePart({
          type: 'subtask',
          state: 'running',
          meta: { child_session_id: 'child-b' },
        }),
      ]),
    ]
    expect(collectRunningChildSessionIds(messages)).toEqual(['child-a', 'child-b'])
  })
})
