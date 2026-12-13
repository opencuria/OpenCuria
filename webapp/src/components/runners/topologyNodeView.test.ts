import { describe, expect, it } from 'vitest'
import type { RunnerTopologyNode } from '@/lib/runnerTopology'
import {
  edgeCurve,
  needsAttention,
  nodeLifecycle,
  nodeObserved,
  vmSample,
} from './topologyNodeView'

function workspaceNode(overrides: Partial<RunnerTopologyNode> = {}): RunnerTopologyNode {
  return { key: 'ws', label: 'Workspace', column: 0, ...overrides }
}

describe('topologyNodeView', () => {
  it('treats only owned unresolved targets as needing attention', () => {
    expect(needsAttention(workspaceNode({ unresolved: true }))).toBe(true)
    expect(needsAttention(workspaceNode({ unresolved: true, unassigned: true }))).toBe(false)
    expect(needsAttention(workspaceNode())).toBe(false)
  })

  it('falls back to unknown without an observed state and has no lifecycle', () => {
    const node = workspaceNode()
    expect(nodeObserved(node)).toBe('unknown')
    expect(nodeLifecycle(node)).toBeUndefined()
  })

  it('reads a VM sample only from plausible counters of a running workspace', () => {
    expect(vmSample(workspaceNode(), {})).toBeNull()
  })

  it('curves forward edges from the right side to the left side', () => {
    const root = new DOMRect(0, 0, 1000, 500)
    const from = new DOMRect(10, 10, 100, 20)
    const to = new DOMRect(300, 50, 100, 20)
    expect(edgeCurve(from, to, root)).toBe('M 110 20 C 205 20, 205 60, 300 60')
    const sameColumn = new DOMRect(10, 100, 100, 20)
    expect(edgeCurve(from, sameColumn, root)).toBe('M 110 20 C 132 20, 132 110, 110 110')
  })
})
