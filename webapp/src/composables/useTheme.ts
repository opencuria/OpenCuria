import { ref, watchEffect, type Ref } from 'vue'
import { usePreferredColorScheme } from '@vueuse/core'
import { STORED, readStored, writeStored } from '@/lib/browserStorage'

export type ThemeMode = 'light' | 'dark' | 'auto'

const mode = ref<ThemeMode>('auto')

const THEME_MODES: readonly ThemeMode[] = ['light', 'dark', 'auto']

function isThemeMode(value: string | null): value is ThemeMode {
  return THEME_MODES.some((theme) => theme === value)
}

/**
 * Composable for managing the application theme.
 *
 * Supports three modes: 'light', 'dark', and 'auto' (system default).
 * Persists the user's choice in browser storage.
 */
export function useTheme(): {
  mode: Ref<ThemeMode>
  isDark: Ref<boolean>
  setTheme: (m: ThemeMode) => void
  toggleTheme: () => void
} {
  const systemPreference = usePreferredColorScheme()
  const isDark = ref(false)

  // Load the stored choice on first call
  const stored = readStored(STORED.theme)
  if (isThemeMode(stored)) mode.value = stored

  watchEffect(() => {
    let resolved: 'light' | 'dark'
    if (mode.value === 'auto') {
      resolved = systemPreference.value === 'dark' ? 'dark' : 'light'
    } else {
      resolved = mode.value
    }

    isDark.value = resolved === 'dark'

    const root = document.documentElement
    if (resolved === 'dark') {
      root.classList.add('dark')
    } else {
      root.classList.remove('dark')
    }
  })

  function setTheme(m: ThemeMode): void {
    mode.value = m
    writeStored(STORED.theme, m)
  }

  function toggleTheme(): void {
    const next: ThemeMode =
      mode.value === 'light' ? 'dark' : mode.value === 'dark' ? 'auto' : 'light'
    setTheme(next)
  }

  return { mode, isDark, setTheme, toggleTheme }
}
