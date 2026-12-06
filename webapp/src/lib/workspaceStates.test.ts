import { describe, expect, it } from 'vitest'

import {
  WORKSPACE_OPERATIONS,
  WORKSPACE_STATUSES,
  isWorkspaceOperation,
  isWorkspaceStatus,
} from './workspaceStates'

describe('workspace states', () => {
  it('accepts the contract values only', () => {
    expect(isWorkspaceStatus('running')).toBe(true)
    expect(isWorkspaceStatus('toString')).toBe(false)
    expect(isWorkspaceStatus('paused')).toBe(false)
    expect(isWorkspaceOperation('capturing_image')).toBe(true)
    expect(isWorkspaceOperation('rebooting')).toBe(false)
  })

  it('lists every value once', () => {
    expect(WORKSPACE_STATUSES).toHaveLength(8)
    expect(new Set(WORKSPACE_OPERATIONS).size).toBe(WORKSPACE_OPERATIONS.length)
    expect(WORKSPACE_OPERATIONS).toContain('synchronizing_credentials')
  })
})
