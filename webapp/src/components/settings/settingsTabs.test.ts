import { describe, expect, it } from 'vitest'
import { resolveSettingsTab } from './settingsTabs'

describe('resolveSettingsTab', () => {

  it('opens Plugins for old skills links', () => {
    expect(resolveSettingsTab('skills')).toBe('plugins')
  })

  it('falls back to general for unknown values', () => {
    expect(resolveSettingsTab('nope')).toBe('general')
    expect(resolveSettingsTab('notifications')).toBe('general')
    expect(resolveSettingsTab(undefined)).toBe('general')
    expect(resolveSettingsTab(null)).toBe('general')
  })
})
