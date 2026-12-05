/** Shared harness fixtures for store and component tests. */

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
