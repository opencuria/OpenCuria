import { describe, expect, it } from 'vitest'
import type { RunnerActivity } from '@opencuria/client/types/runners'

import { runnerActivityGroups, runnerActivityLabel } from './runnerActivity'

function activity(overrides: Partial<RunnerActivity>): RunnerActivity {
  return {
    id: 'a1',
    kind: 'operation',
    state: 'history',
    outcome: 'completed',
    title: 'Build image',
    summary: '',
    diagnostic: '',
    target_name: '',
    operation_ids: [],
    created_at: '2026-01-01T00:00:00Z',
    ...overrides,
  }
}

describe('runnerActivity', () => {
  it('groups activities by their server state, keeping the order', () => {
    const first = activity({ id: '1', state: 'attention' })
    const second = activity({ id: '2', state: 'active' })
    const third = activity({ id: '3', state: 'history' })
    const fourth = activity({ id: '4', state: 'attention' })
    expect(runnerActivityGroups([first, second, third, fourth])).toEqual({
      attention: [first, fourth],
      active: [second],
      history: [third],
    })
    expect(runnerActivityGroups()).toEqual({ attention: [], active: [], history: [] })
  })

  it('labels the state, then the outcome of finished work', () => {
    expect(runnerActivityLabel(activity({ state: 'attention', outcome: 'failed' }))).toBe(
      'Needs attention',
    )
    expect(runnerActivityLabel(activity({ state: 'active', outcome: 'recovering' }))).toBe(
      'Recovering',
    )
    expect(runnerActivityLabel(activity({ state: 'active', outcome: 'running' }))).toBe(
      'In progress',
    )
    const finished = ['failed', 'resolved', 'cancelled', 'completed', 'other'].map((outcome) =>
      runnerActivityLabel(activity({ outcome })),
    )
    expect(finished).toEqual(['Failed', 'Handled', 'Cancelled', 'Completed', 'Finished'])
  })
})
