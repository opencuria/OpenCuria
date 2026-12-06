import type { HarnessConversation, HarnessSession } from '@opencuria/chat-core/harness'

/** Milliseconds of a backend timestamp, NaN when it is missing or unparsable. */
function timestamp(value: string | null | undefined): number {
  return value ? Date.parse(value) : Number.NaN
}

/** True only when both timestamps are known and `a` is later. */
function isNewer(a: string | null | undefined, b: string | null | undefined): boolean {
  const [first, second] = [timestamp(a), timestamp(b)]
  return Number.isFinite(first) && Number.isFinite(second) && first > second
}

/**
 * The conversations feed can know a generated title before the workspace's
 * session snapshot does. Prefer that title only when its backend timestamp is
 * newer, so an older feed response cannot undo a recent local rename.
 */
export function resolveActiveChatTitle(
  session: HarnessSession | null,
  workspaceId: string,
  conversations: readonly HarnessConversation[],
): string | null {
  if (session?.workspace_id !== workspaceId) return null

  const sessionTitle = session.title.trim() || null
  const conversation = conversations.find(
    (row) => row.session_id === session.id && row.workspace_id === workspaceId,
  )
  const conversationTitle = conversation?.title.trim()
  if (!conversation || !conversationTitle) return sessionTitle
  if (!sessionTitle) return conversationTitle
  return isNewer(conversation.updated_at, session.updated_at) ? conversationTitle : sessionTitle
}
