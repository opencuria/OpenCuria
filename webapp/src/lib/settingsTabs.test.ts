import { describe, expect, it } from 'vitest'
import { resolveSettingsTab, settingsTabHref } from './settingsTabs'

describe('resolveSettingsTab', () => {
  it('resolves current tabs', () => {
    expect(resolveSettingsTab('plugins')).toBe('plugins')
    expect(resolveSettingsTab('account')).toBe('account')
    expect(resolveSettingsTab('instance')).toBe('instance')
  })

  it('falls back to general for unknown values', () => {
    expect(resolveSettingsTab('skills')).toBe('general')
    expect(resolveSettingsTab('notifications')).toBe('general')
    expect(resolveSettingsTab(undefined)).toBe('general')
    expect(resolveSettingsTab(null)).toBe('general')
  })
})

describe('settingsTabHref', () => {
  it('keeps the page and its query and opens the sheet on the tab', () => {
    expect(settingsTabHref('windows', 'https://app.test/workspaces/ws-1?tab=git')).toBe(
      'https://app.test/workspaces/ws-1?tab=git&settings=windows',
    )
  })

  it('replaces the tab a deep link already names', () => {
    expect(settingsTabHref('credentials', 'https://app.test/?settings=plugins')).toBe(
      'https://app.test/?settings=credentials',
    )
  })
})
