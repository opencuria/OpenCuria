import { describe, expect, it } from 'vitest'

import { gitBranchColor } from './gitGraph'

describe('gitBranchColor', () => {
  it('cycles through the eight theme branch colours', () => {
    expect(gitBranchColor(0)).toBe('var(--git-branch-1)')
    expect(gitBranchColor(7)).toBe('var(--git-branch-8)')
    expect(gitBranchColor(8)).toBe('var(--git-branch-1)')
    expect(gitBranchColor(13)).toBe('var(--git-branch-6)')
  })

  it('falls back to the muted colour for lanes outside the palette', () => {
    expect(gitBranchColor(-1)).toBe('var(--muted-foreground)')
    expect(gitBranchColor(Number.NaN)).toBe('var(--muted-foreground)')
  })
})
