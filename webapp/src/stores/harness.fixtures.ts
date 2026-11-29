/** Shared harness fixtures for store and component tests. */

import type { HarnessTimeline } from '@opencuria/client/types/harness'

/** Every timeline field besides the session and its messages, empty. */
export const emptyTimeline = {
  permissions: [],
  questions: [],
  steers: [],
  scheduled_messages: [],
  older_count: 0,
  todos: [],
} satisfies Omit<HarnessTimeline, 'session' | 'messages'>
