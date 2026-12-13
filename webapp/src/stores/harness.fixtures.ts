/** Shared harness fixtures for store and component tests. */

import { vi } from 'vitest'
import type { HarnessTimeline } from '@opencuria/client/types/harness'
import type { NewChatDraft } from '@/stores/scheduledChat'

/** Every timeline field besides the session and its messages, empty. */
export const emptyTimeline = {
  permissions: [],
  questions: [],
  steers: [],
  scheduled_messages: [],
  older_count: 0,
  todos: [],
} satisfies Omit<HarnessTimeline, 'session' | 'messages'>

/** A new chat in `ws-1` with an empty selection; `overrides` set what a test checks. */
export function buildNewChatDraft(overrides: Partial<NewChatDraft> = {}): NewChatDraft {
  return {
    workspaceId: 'ws-1',
    prompt: 'hello',
    mode: 'build',
    model: '',
    skillIds: [],
    reasoningEffort: '',
    harnessId: 'native',
    ...overrides,
  }
}

/**
 * `@/services/harness.api` with the session list, parts, todos and read calls
 * answering empty; `overrides` replaces or adds mocked calls. Load it from a
 * mock factory: `vi.mock('@/services/harness.api', async () =>
 * (await import('@/stores/harness.fixtures')).harnessApiModule())`.
 */
export async function harnessApiModule(overrides: Record<string, unknown> = {}) {
  const actual =
    await vi.importActual<typeof import('@/services/harness.api')>('@/services/harness.api')
  return {
    ...actual,
    listHarnessParts: vi.fn().mockResolvedValue({ session: {}, messages: [] }),
    listHarnessTodos: vi.fn().mockResolvedValue([]),
    listHarnessSessions: vi.fn().mockResolvedValue([]),
    markHarnessSessionRead: vi.fn().mockResolvedValue(undefined),
    ...overrides,
  }
}
