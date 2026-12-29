/** Grouped props of the shared chat composer (`HarnessChatInput`). */
import { computed, reactive, type ComputedRef } from 'vue'
import type { HarnessId, HarnessSessionMode } from '@opencuria/chat-core/harness'
import type { SelectableSkill } from '@opencuria/chat-core/plugins'
import type { ComposerMentionProps } from '@/composables/composer/useComposerMentions'
import type { ComposerSelectionProps } from '@/composables/composer/useComposerModels'
import type { ComposerTask } from '@/composables/composer/useComposerTaskSync'
import type { FileNode } from '@/types'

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

/** The grouped props `flattenComposerProps` reads. */
interface GroupedComposerProps {
  session?: ComposerSession | undefined
  selection?: ComposerSelection | undefined
  files?: FileNode[] | undefined
  skillOptions?: SelectableSkill[] | undefined
  mentionControl?: ComposerMentionControl | undefined
  task?: ComposerTask | undefined
}

/**
 * The grouped props in the flat shapes the composer's composables read, one
 * computed per field. Hosts pass fresh group objects on every render, so a
 * reader must rerun only when its own value changes: otherwise each host
 * render rebuilds the `@`/`/` list the host mirrors into its sheet stack,
 * which renders the host again, without end.
 */
export function flattenComposerProps(props: GroupedComposerProps): {
  workspaceId: ComputedRef<string | undefined>
  selection: Readonly<ComposerSelectionProps>
  mentions: Readonly<ComposerMentionProps>
} {
  const workspaceId = computed(() => props.session?.workspaceId)
  return {
    workspaceId,
    selection: reactive({
      workspaceId,
      sessionId: computed(() => props.session?.sessionId),
      sessionModel: computed(() => props.session?.sessionModel),
      engineLocked: computed(() => props.session?.engineLocked),
      restoreLastSelection: computed(() => props.session?.restoreLastSelection),
      model: computed(() => props.selection?.model),
      effort: computed(() => props.selection?.effort),
      mode: computed(() => props.selection?.mode),
      harnessId: computed(() => props.selection?.harnessId),
    }),
    mentions: reactive({
      workspaceId,
      files: computed(() => props.files),
      skillOptions: computed(() => props.skillOptions),
      mentionControlled: computed(() => props.mentionControl !== undefined),
      mentionActiveIndex: computed(() => props.mentionControl?.activeIndex),
      filesAvailable: computed(() => props.task?.filesAvailable),
    }),
  }
}
