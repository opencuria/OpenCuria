import { describe, expect, it } from 'vitest'
import { resolveSettingsTab } from './settingsTabs'

describe('resolveSettingsTab', () => {
  it('resolves current tabs', () => {
    expect(resolveSettingsTab('plugins')).toBe('plugins')
    expect(resolveSettingsTab('account')).toBe('account')
  })

  it('falls back to general for unknown values', () => {
    expect(resolveSettingsTab('skills')).toBe('general')
    expect(resolveSettingsTab('notifications')).toBe('general')
    expect(resolveSettingsTab(undefined)).toBe('general')
    expect(resolveSettingsTab(null)).toBe('general')
  })
})
