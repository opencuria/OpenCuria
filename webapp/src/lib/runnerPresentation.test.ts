import { describe, expect, it } from 'vitest'
import { buildStorageGeneration } from '@opencuria/client/types/runners.fixtures'

import {
  currentRunnerDefault,
  generationLabel,
  runnerStateClass,
  runnerStateLabel,
  storageVersionTitle,
} from './runnerPresentation'

describe('runnerPresentation', () => {
  it('treats only a live current assignment as the runner default', () => {
    expect(currentRunnerDefault(buildStorageGeneration({ is_current: true }))).toBe(true)
    expect(currentRunnerDefault(buildStorageGeneration({ is_current: false }))).toBe(false)
    expect(
      currentRunnerDefault(buildStorageGeneration({ is_current: true, status: 'deleted' })),
    ).toBe(false)
    for (const assignment of ['deleted', 'retired', 'deactivated']) {
      expect(
        currentRunnerDefault(
          buildStorageGeneration({ is_current: true, assignment_status: assignment }),
        ),
      ).toBe(false)
    }
  })

  it('labels a generation by its most important trait', () => {
    const label = (overrides: Parameters<typeof buildStorageGeneration>[0]) =>
      generationLabel(buildStorageGeneration(overrides))
    expect(label({ status: 'deleted', is_current: true })).toBe('Deleted')
    expect(label({ is_current: true, is_pending: true })).toBe('Current default')
    expect(label({ is_pending: true, is_latest: true })).toBe('Pending attempt')
    expect(label({ is_latest: true, retention: 'kept' })).toBe('Latest')
    expect(label({ retention: 'kept' })).toBe('Kept')
    expect(label({ retention: 'expires_when_unused' })).toBe('Removed when unused')
    expect(label({ origin_type: 'workspace_capture' })).toBe('Capture')
    expect(label({})).toBe('History')
  })

  it('titles a version by its line and generation', () => {
    expect(
      storageVersionTitle(buildStorageGeneration({ line_name: 'Ubuntu', generation: 3 })),
    ).toBe('Ubuntu · v3')
    expect(storageVersionTitle(buildStorageGeneration({ line_name: '', name: 'Raw' }))).toBe('Raw')
    expect(storageVersionTitle(buildStorageGeneration({ generation: 0 }))).toBe('Image · v0')
  })

  it('colours and names runner states', () => {
    expect(runnerStateClass('delete_failed')).toContain('text-destructive')
    expect(runnerStateClass('intervention_required')).toContain('text-destructive')
    expect(runnerStateClass('building')).toContain('text-warning')
    expect(runnerStateClass('reconfirmation_required')).toContain('text-warning')
    expect(runnerStateClass('present')).toContain('text-muted-foreground')
    expect(runnerStateClass(null)).toContain('text-muted-foreground')
    expect(runnerStateLabel('pending_deletion')).toBe('pending deletion')
    expect(runnerStateLabel(undefined)).toBe('unknown')
    expect(runnerStateLabel('')).toBe('unknown')
  })
})
