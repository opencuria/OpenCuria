/** Grouped props of the shared chat composer (`HarnessChatInput`). */
import type { HarnessId, HarnessSessionMode } from '@opencuria/chat-core/harness'

/** Where the composer sends: workspace, chat and what of the chat is fixed. */
export interface ComposerSession {
  workspaceId?: string | undefined
  sessionId?: string | null | undefined
  /** Persisted session model, never the editable composer selection. */
  sessionModel?: string | undefined
  engineLocked?: boolean | undefined
  /** New-chat surfaces opt in; existing sessions and task editors keep their selection. */
  restoreLastSelection?: boolean | undefined
}

/** The editable run selection; changes come back as `update:*` events. */
export interface ComposerSelection {
  model?: string | undefined
  effort?: string | undefined
  mode?: HarnessSessionMode | undefined
  harnessId?: HarnessId | undefined
}

/** Context window usage shown by the context ring. */
export interface ComposerContextUsage {
  used?: number | undefined
  limit?: number | undefined
  open?: boolean | undefined
}

/**
 * External mention navigation mirrored from the parent sheet stack: the
 * composer renders no popup itself and emits `mention-select` instead of
 * inserting candidates directly.
 */
export interface ComposerMentionControl {
  activeIndex: number
}

/**
 * External drag state mirrored from the surrounding drop zone (chat history
 * or home view). Renders a subtle highlight on the composer card only;
 * there is no full-area overlay. Drop handling lives in the parent, which
 * forwards files via the exposed `uploadChatFiles`.
 */
export interface ChatUploadDragState {
  active: boolean
  uploading: boolean
}

/** The part of `ComposerRichEditor`'s exposed API the composer uses. */
export interface ComposerEditor {
  cursor(): number
  value(): string
  focus(atEnd?: boolean): void
  setCursor(offset: number): void
  resize(): void
  el: HTMLElement | null
}
