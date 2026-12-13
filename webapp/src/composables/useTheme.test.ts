import { afterEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'

import { STORED, readStored, writeStored } from '@/lib/browserStorage'
import { useTheme } from './useTheme'

/** jsdom has no matchMedia: report the system colour scheme. */
function systemPrefersDark(dark: boolean): void {
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: dark && query.includes('dark'),
    media: query,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
    addListener: () => undefined,
    removeListener: () => undefined,
  }))
}

afterEach(() => {
  useTheme().setTheme('auto')
  vi.unstubAllGlobals()
})

describe('useTheme', () => {
  it('applies and stores an explicit choice', async () => {
    systemPrefersDark(false)
    const theme = useTheme()
    theme.setTheme('dark')
    await nextTick()
    expect(theme.isDark.value).toBe(true)
    expect(document.documentElement.classList.contains('dark')).toBe(true)
    expect(readStored(STORED.theme)).toBe('dark')
    theme.setTheme('light')
    await nextTick()
    expect(document.documentElement.classList.contains('dark')).toBe(false)
  })

  it('follows the system in auto mode', async () => {
    systemPrefersDark(true)
    const theme = useTheme()
    theme.setTheme('auto')
    await nextTick()
    expect(theme.isDark.value).toBe(true)
  })

  it('cycles light, dark, auto', () => {
    systemPrefersDark(false)
    const theme = useTheme()
    theme.setTheme('light')
    theme.toggleTheme()
    expect(theme.mode.value).toBe('dark')
    theme.toggleTheme()
    expect(theme.mode.value).toBe('auto')
    theme.toggleTheme()
    expect(theme.mode.value).toBe('light')
  })

  it('reads a stored choice and ignores an unknown one', () => {
    systemPrefersDark(false)
    writeStored(STORED.theme, 'dark')
    expect(useTheme().mode.value).toBe('dark')
    writeStored(STORED.theme, 'sepia')
    expect(useTheme().mode.value).toBe('dark')
  })
})
