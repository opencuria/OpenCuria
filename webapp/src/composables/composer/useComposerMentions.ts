/**
 * `@` mentions and `/` skills of the chat composer: candidate lists, workspace
 * file search, keyboard navigation and the scheduled-task suggestion popover.
 */
import { computed, nextTick, ref, useId, watch, type ComputedRef, type Ref } from 'vue'
import type { SelectableSkill } from '@opencuria/chat-core/plugins'
import {
  applyMentionCandidate,
  consumeSlashQuery,
  detectMentionQuery,
  detectSlashQuery,
  filterMentionCandidates,
  filterSkillCandidates,
  flattenFilePaths,
  mentionFileSearchQuery,
  mergeMentionFilePaths,
  MENTION_FIND_LIMIT,
  type MentionCandidate,
} from '@opencuria/chat-core/harnessMentions'
import { subscribeToWorkspace } from '@/services/socket'
import { useFileExplorerStore } from '@/stores/fileExplorer'
import type { FileNode } from '@/types'

export interface ComposerMentionProps {
  workspaceId?: string | undefined
  files?: FileNode[] | undefined
  skillOptions?: SelectableSkill[] | undefined
  mentionControlled?: boolean | undefined
  mentionActiveIndex?: number | undefined
  filesAvailable?: boolean | undefined
}

/** What mentions need from the composer's editor; `ComposerRichEditor` exposes it. */
interface ComposerEditorHandle {
  /** Caret offset in the plain text. */
  cursor(): number
  /** The plain text, mentions included. */
  value(): string
  focus(atEnd?: boolean): void
  setCursor(offset: number): void
}

export interface ComposerMentionOptions {
  isScheduledTask: ComputedRef<boolean>
  /** Skills only apply at run start; a steer cannot carry them. */
  steering: ComputedRef<boolean>
  editor: Ref<ComposerEditorHandle | null>
  prompt: Ref<string>
  addSkill(id: string): void
  /** Enter without Shift outside an open suggestion list. */
  submit(): void
  /** Controlled mode: the parent's sheet stack mirrors the suggestions. */
  onChange(open: boolean, query: string, candidates: MentionCandidate[], index: number): void
  onSelect(candidate: MentionCandidate): void
}

const MENTION_FIND_DEBOUNCE_MS = 150

export function useComposerMentions(
  props: Readonly<ComposerMentionProps>,
  options: ComposerMentionOptions,
) {
  const { isScheduledTask, steering, prompt } = options
  const textareaRef = options.editor
  const fileExplorer = useFileExplorerStore()
  const mentionOpen = ref(false)
  const mentionIndex = ref(0)
  const mentionQuery = ref('')
  const composerKind = ref<'mention' | 'skill' | null>(null)
  const mentionSearchPaths = ref<string[]>([])
  let mentionFindTimer: ReturnType<typeof setTimeout> | null = null
  let mentionFindGeneration = 0
  let mentionSearchStarted = false
  let releaseMentionSubscription: (() => void) | null = null

  const composerId = useId()
  const mentionListboxId = `composer-mentions-${composerId}`
  const skillListboxId = `composer-skills-${composerId}`
  const activeListboxId = computed(() =>
    composerKind.value === 'skill' ? skillListboxId : mentionListboxId,
  )
  const activeOptionId = computed(
    () => `${activeListboxId.value}-option-${String(mentionIndex.value)}`,
  )
  const suggestionOpen = computed(
    () => isScheduledTask.value && mentionOpen.value && mentionCandidates.value.length > 0,
  )
  const suggestionAnchor = ref<HTMLElement | null>(null)
  function suggestionContentElement(): HTMLElement | null {
    return (
      document
        .getElementById(activeListboxId.value)
        ?.closest<HTMLElement>('[data-testid="composer-suggestions-portal"]') ?? null
    )
  }
  const suggestionMaxHeight = ref(192)
  let suggestionResizeObserver: ResizeObserver | null = null
  let suggestionVerticalOffset = 0

  function clampSuggestionIntoViewport(): void {
    const content = suggestionContentElement()
    if (!content) return
    const viewport = window.visualViewport
    const viewportTop = viewport?.offsetTop ?? 0
    const viewportBottom = viewportTop + (viewport?.height ?? window.innerHeight)
    const rect = content.getBoundingClientRect()
    // Keep the Popper placement on top; in cramped viewports, offset only the
    // portalled overlay so at least one option remains reachable without layout shift.
    const baseTop = rect.top - suggestionVerticalOffset
    const maxTop = Math.max(viewportTop + 8, viewportBottom - 8 - rect.height)
    const nextOffset = Math.min(Math.max(baseTop, viewportTop + 8), maxTop) - baseTop
    suggestionVerticalOffset = nextOffset
    content.style.translate = `0 ${String(nextOffset)}px`
  }

  function updateSuggestionMaxHeight(): void {
    const anchor = suggestionAnchor.value
    if (!anchor) return
    const viewport = window.visualViewport
    const viewportTop = viewport?.offsetTop ?? 0
    const viewportBottom = viewportTop + (viewport?.height ?? window.innerHeight)
    const viewportHeight = Math.max(1, viewportBottom - viewportTop)
    const maxVisibleHeight = Math.max(1, viewportHeight - 16)
    const minVisibleHeight = Math.min(48, maxVisibleHeight)
    const anchorRect = anchor.getBoundingClientRect()
    if (anchorRect.height === 0) {
      // jsdom and hidden layout containers don't provide viewport coordinates.
      suggestionMaxHeight.value = 192
      return
    }
    const availableAbove = Math.floor(anchorRect.top - viewportTop - 8)
    suggestionMaxHeight.value = Math.min(
      maxVisibleHeight,
      Math.max(minVisibleHeight, Math.min(192, availableAbove)),
    )
    suggestionVerticalOffset = 0
    const content = suggestionContentElement()
    if (content) content.style.translate = ''
    void nextTick(clampSuggestionIntoViewport)
  }

  function stopObservingSuggestionViewport(): void {
    suggestionResizeObserver?.disconnect()
    suggestionResizeObserver = null
    window.removeEventListener('resize', updateSuggestionMaxHeight)
    window.removeEventListener('scroll', updateSuggestionMaxHeight, true)
    window.visualViewport?.removeEventListener('resize', updateSuggestionMaxHeight)
    window.visualViewport?.removeEventListener('scroll', updateSuggestionMaxHeight)
  }

  watch(suggestionOpen, async (open) => {
    stopObservingSuggestionViewport()
    if (!open) return
    await nextTick()
    suggestionVerticalOffset = 0
    const content = suggestionContentElement()
    if (content) content.style.translate = ''
    updateSuggestionMaxHeight()
    if (typeof ResizeObserver !== 'undefined' && suggestionAnchor.value) {
      suggestionResizeObserver = new ResizeObserver(() => {
        updateSuggestionMaxHeight()
        clampSuggestionIntoViewport()
      })
      suggestionResizeObserver.observe(suggestionAnchor.value)
      const content = suggestionContentElement()
      if (content) suggestionResizeObserver.observe(content)
    }
    window.addEventListener('resize', updateSuggestionMaxHeight)
    window.addEventListener('scroll', updateSuggestionMaxHeight, true)
    window.visualViewport?.addEventListener('resize', updateSuggestionMaxHeight)
    window.visualViewport?.addEventListener('scroll', updateSuggestionMaxHeight)
  })

  watch(
    () => props.filesAvailable,
    (available) => {
      if (!isScheduledTask.value) return
      if (!available) {
        cancelMentionFileSearch()
      } else if (mentionOpen.value && composerKind.value === 'mention') {
        scheduleMentionFileSearch(mentionQuery.value)
      }
    },
  )

  /**
   * Locally filtered mention/skill candidates. In controlled (sheet-stack) mode the
   * parent mirrors this list into the topmost stack sheet.
   */
  const mentionCandidates = computed<MentionCandidate[]>(() => {
    if (!mentionOpen.value) return []
    if (composerKind.value === 'skill') {
      return filterSkillCandidates(mentionQuery.value, props.skillOptions ?? [])
    }
    return filterMentionCandidates(
      mentionQuery.value,
      mergeMentionFilePaths(mentionSearchPaths.value, flattenFilePaths(props.files ?? [])),
    )
  })

  const mentionPopupCandidates = computed<MentionCandidate[]>(() =>
    props.mentionControlled ? [] : mentionCandidates.value,
  )
  watch(
    [mentionOpen, mentionQuery, mentionCandidates, mentionIndex],
    ([open, query, candidates, index]) => {
      if (props.mentionControlled) options.onChange(open, query, candidates, index)
    },
  )
  watch(
    () => props.mentionActiveIndex,
    (index) => {
      if (props.mentionControlled && typeof index === 'number') mentionIndex.value = index
    },
  )
  watch(
    () => props.mentionControlled,
    (controlled) => {
      if (controlled)
        options.onChange(
          mentionOpen.value,
          mentionQuery.value,
          mentionCandidates.value,
          mentionIndex.value,
        )
    },
  )
  watch(mentionCandidates, (candidates) => {
    if (mentionIndex.value >= candidates.length)
      mentionIndex.value = Math.max(0, candidates.length - 1)
  })

  function requestMentionSelect(candidate: MentionCandidate): void {
    if (props.mentionControlled) {
      options.onSelect(candidate)
      return
    }
    chooseMention(candidate)
  }

  function cancelMentionFileSearch(): void {
    mentionFindGeneration += 1
    mentionSearchPaths.value = []
    mentionSearchStarted = false
    if (mentionFindTimer) {
      clearTimeout(mentionFindTimer)
      mentionFindTimer = null
    }
  }

  function closeComposerQuery(): void {
    mentionOpen.value = false
    mentionIndex.value = 0
    mentionQuery.value = ''
    composerKind.value = null
    mentionSearchPaths.value = []
    mentionSearchStarted = false
    mentionFindGeneration += 1
    if (mentionFindTimer) {
      clearTimeout(mentionFindTimer)
      mentionFindTimer = null
    }
  }

  async function runMentionFileSearch(workspaceId: string, query: string): Promise<void> {
    const generation = ++mentionFindGeneration
    if (isScheduledTask.value && !releaseMentionSubscription)
      releaseMentionSubscription = subscribeToWorkspace(workspaceId)
    try {
      const paths = await fileExplorer.findFiles(workspaceId, query, MENTION_FIND_LIMIT)
      if (
        generation !== mentionFindGeneration ||
        workspaceId !== props.workspaceId ||
        (isScheduledTask.value && props.filesAvailable === false) ||
        composerKind.value !== 'mention'
      )
        return
      mentionSearchPaths.value = paths
    } catch {
      if (generation === mentionFindGeneration) mentionSearchPaths.value = []
    }
  }

  function scheduleMentionFileSearch(rawQuery: string): void {
    mentionFindGeneration += 1
    const fileQuery = mentionFileSearchQuery(rawQuery)
    if (
      fileQuery === null ||
      !props.workspaceId ||
      (isScheduledTask.value && props.filesAvailable === false)
    ) {
      mentionSearchPaths.value = []
      return
    }
    if (mentionFindTimer) {
      clearTimeout(mentionFindTimer)
      mentionFindTimer = null
    }
    const workspaceId = props.workspaceId
    const run = () => {
      void runMentionFileSearch(workspaceId, fileQuery)
    }
    if (!mentionSearchStarted) {
      mentionSearchStarted = true
      run()
      return
    }
    mentionFindTimer = setTimeout(run, MENTION_FIND_DEBOUNCE_MS)
  }

  function refreshComposerQuery(): void {
    const el = textareaRef.value
    if (!el) return
    const cursor = el.cursor()
    const text = el.value()
    const mention = detectMentionQuery(text, cursor)
    if (mention !== null) {
      if (composerKind.value !== 'mention') cancelMentionFileSearch()
      composerKind.value = 'mention'
      mentionQuery.value = mention
      mentionIndex.value = 0
      mentionOpen.value = true
      scheduleMentionFileSearch(mention)
      return
    }
    // Skills only apply at run start; a steer cannot carry them.
    const slash = steering.value ? null : detectSlashQuery(text, cursor)
    if (slash !== null) {
      if (composerKind.value === 'mention') cancelMentionFileSearch()
      composerKind.value = 'skill'
      mentionQuery.value = slash
      mentionIndex.value = 0
      mentionOpen.value = true
      return
    }
    closeComposerQuery()
  }

  function chooseMention(candidate: MentionCandidate): void {
    const el = textareaRef.value
    if (!el) return
    const cursor = el.cursor()
    const text = el.value()
    if (candidate.kind === 'skill') {
      options.addSkill(candidate.insert)
      const next = consumeSlashQuery(text, cursor)
      prompt.value = next.text
      closeComposerQuery()
      void nextTick(() => {
        el.focus()
        el.setCursor(next.cursor)
      })
      return
    }
    if (isScheduledTask.value && candidate.kind === 'file' && props.filesAvailable === false) {
      closeComposerQuery()
      return
    }
    const next = applyMentionCandidate(text, cursor, candidate)
    prompt.value = next.text
    closeComposerQuery()
    void nextTick(() => {
      el.focus()
      el.setCursor(next.cursor)
    })
  }

  function onPromptKeydown(e: KeyboardEvent): void {
    if (e.isComposing) return
    if (mentionOpen.value && mentionCandidates.value.length > 0) {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault()
        const delta = e.key === 'ArrowDown' ? 1 : -1
        const count = mentionCandidates.value.length
        mentionIndex.value = (mentionIndex.value + delta + count) % count
        return
      }
      if (e.key === 'Tab' && !e.shiftKey) {
        const candidate = mentionCandidates.value[mentionIndex.value]
        if (candidate) {
          e.preventDefault()
          requestMentionSelect(candidate)
          return
        }
      }
      if (e.key === 'Enter') {
        const candidate = mentionCandidates.value[mentionIndex.value]
        if (candidate) {
          e.preventDefault()
          requestMentionSelect(candidate)
          return
        }
      }
      if (e.key === 'Escape') {
        e.preventDefault()
        e.stopPropagation()
        closeComposerQuery()
        return
      }
    }
    if (e.key === 'Enter' && !e.shiftKey && !isScheduledTask.value) {
      e.preventDefault()
      options.submit()
    }
  }

  function onSuggestionOpenChange(open: boolean): void {
    if (!open && mentionOpen.value) closeComposerQuery()
  }

  /** Drop the workspace subscription a scheduled-task file search opened. */
  function releaseSubscription(): void {
    releaseMentionSubscription?.()
    releaseMentionSubscription = null
  }

  function dispose(): void {
    if (mentionFindTimer) {
      clearTimeout(mentionFindTimer)
      mentionFindTimer = null
    }
    stopObservingSuggestionViewport()
    releaseSubscription()
  }

  return {
    mentionIndex,
    mentionSearchPaths,
    composerKind,
    activeListboxId,
    activeOptionId,
    suggestionOpen,
    suggestionAnchor,
    suggestionMaxHeight,
    clampSuggestionIntoViewport,
    mentionCandidates,
    mentionPopupCandidates,
    requestMentionSelect,
    closeComposerQuery,
    refreshComposerQuery,
    chooseMention,
    onPromptKeydown,
    onSuggestionOpenChange,
    releaseSubscription,
    dispose,
  }
}
