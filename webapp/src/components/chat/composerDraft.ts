import type { HarnessId, HarnessSessionMode } from '@opencuria/chat-core/harness'
import type { NewChatDraft } from '@/stores/scheduledChat'

/** A prompt the composer hands over to be sent now or at a later time. */
export interface ComposerDraft {
  prompt: string
  mode: HarnessSessionMode
  model: string
  skillIds: string[]
  effort: string
  harnessId: HarnessId
}

/** The new chat that `draft` starts in `workspaceId` when it is scheduled. */
export function newChatDraft(workspaceId: string, draft: ComposerDraft): NewChatDraft {
  const { effort, ...options } = draft
  return { workspaceId, ...options, reasoningEffort: effort }
}
