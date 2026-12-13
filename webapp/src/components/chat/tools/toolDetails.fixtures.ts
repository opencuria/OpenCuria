/** Tool parts for the tool detail component tests. */
import type { HarnessPart } from '@opencuria/chat-core/harness'

/** Where tools save media they show in a chat. */
export const MEDIA = '/workspace/.opencuria/tool-media'

/** A completed tool part; each test sets what it checks. */
export function makePart(overrides: Partial<HarnessPart> = {}): HarnessPart {
  return {
    id: 'part-1',
    session_id: 'session-1',
    type: 'tool',
    state: 'completed',
    title: '',
    output: '',
    ...overrides,
  }
}
