/**
 * Module doubles the composer tests mock with, e.g.
 * `vi.mock('vue-sonner', async () => (await import('./composerModules.fixtures')).sonnerModule)`.
 * This module imports neither double's real module statically, so mock factories may load it.
 */
import { vi } from 'vitest'

/** `vue-sonner` with silent toasts. */
export const sonnerModule = {
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    warning: vi.fn(),
    info: vi.fn(),
  },
}

/** `@/services/harness.api` with the composer's catalog and recent-model calls mocked. */
export async function harnessApiModule() {
  const actual =
    await vi.importActual<typeof import('@/services/harness.api')>('@/services/harness.api')
  return {
    ...actual,
    listEngineModels: vi.fn(),
    listHarnessEngines: vi.fn(),
    listAgentConfigs: vi.fn(),
    listRecentModels: vi.fn().mockResolvedValue([]),
    saveRecentModel: vi.fn(),
  }
}
