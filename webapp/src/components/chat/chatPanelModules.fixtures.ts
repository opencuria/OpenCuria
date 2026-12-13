/**
 * Module doubles the chat panel tests mock with, e.g.
 * `vi.mock('@/services/socket', async () => (await import('./chatPanelModules.fixtures')).socketModule)`.
 * No double's real module is imported statically, so mock factories may load this module.
 */
import { vi } from 'vitest'

/** `@/services/socket` without a connection. */
export const socketModule = {
  subscribeToWorkspace: vi.fn(() => () => undefined),
  unsubscribeFromWorkspace: vi.fn(),
  onEvent: vi.fn(() => () => undefined),
  onReconnect: vi.fn(() => () => undefined),
}

/** `@/stores/skills` with no skills. */
export const skillsModule = {
  useSkillStore: () => ({
    skills: [],
    fetchSkills: vi.fn().mockResolvedValue(undefined),
  }),
}

/** `@/services/harness.api` answering the panel's loads with empty chats. */
export async function harnessApiModule() {
  const actual =
    await vi.importActual<typeof import('@/services/harness.api')>('@/services/harness.api')
  return {
    ...actual,
    listHarnessSessions: vi.fn().mockResolvedValue([]),
    listHarnessParts: vi.fn().mockResolvedValue({ session: {}, messages: [] }),
    listHarnessTodos: vi.fn().mockResolvedValue([]),
    getProviderConfig: vi.fn().mockResolvedValue({
      small_model: 'model-small',
      small_effort: '',
    }),
    listEngineModels: vi.fn().mockResolvedValue([]),
    listRecentModels: vi.fn().mockResolvedValue([]),
    saveRecentModel: vi.fn(),
    markHarnessSessionRead: vi.fn().mockResolvedValue(undefined),
    dismissHarnessNotice: vi.fn().mockResolvedValue(undefined),
  }
}
