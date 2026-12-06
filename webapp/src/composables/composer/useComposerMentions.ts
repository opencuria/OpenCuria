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

const DEFAULT_SUGGESTION_HEIGHT = 192
const VIEWPORT_MARGIN = 8

/** The visual viewport's vertical bounds (the layout viewport where there is none). */
function viewportBounds(): { top: number; bottom: number } {
  const viewport = window.visualViewport
  const top = viewport?.offsetTop ?? 0
  return { top, bottom: top + (viewport?.height ?? window.innerHeight) }
}

/** The tallest suggestion list that fits above an anchor at `anchorTop`. */
function suggestionHeightAbove(anchorTop: number): number {
  const { top, bottom } = viewportBounds()
  const maxVisibleHeight = Math.max(1, Math.max(1, bottom - top) - 2 * VIEWPORT_MARGIN)
  const minVisibleHeight = Math.min(48, maxVisibleHeight)
  const availableAbove = Math.floor(anchorTop - top - VIEWPORT_MARGIN)
  return Math.min(
    maxVisibleHeight,
    Math.max(minVisibleHeight, Math.min(DEFAULT_SUGGESTION_HEIGHT, availableAbove)),
  )
}

/** The scheduled-task suggestion popover kept inside the visual viewport. */
function createSuggestionViewport(open: Ref<boolean>, listboxId: Ref<string>) {
  const suggestionAnchor = ref<HTMLElement | null>(null)
  const suggestionMaxHeight = ref(DEFAULT_SUGGESTION_HEIGHT)
  const layout: { observer: ResizeObserver | null; verticalOffset: number } = {
    observer: null,
    verticalOffset: 0,
  }

  function suggestionContentElement(): HTMLElement | null {
    return (
      document
        .getElementById(listboxId.value)
        ?.closest<HTMLElement>('[data-testid="composer-suggestions-portal"]') ?? null
    )
  }

  function resetOffset(): void {
    layout.verticalOffset = 0
    const content = suggestionContentElement()
    if (content) content.style.translate = ''
  }

  function clampSuggestionIntoViewport(): void {
    const content = suggestionContentElement()
    if (!content) return
    const { top, bottom } = viewportBounds()
    const rect = content.getBoundingClientRect()
    // Keep the Popper placement on top; in cramped viewports, offset only the
    // portalled overlay so at least one option remains reachable without layout shift.
    const baseTop = rect.top - layout.verticalOffset
    const maxTop = Math.max(top + VIEWPORT_MARGIN, bottom - VIEWPORT_MARGIN - rect.height)
    const nextOffset = Math.min(Math.max(baseTop, top + VIEWPORT_MARGIN), maxTop) - baseTop
    layout.verticalOffset = nextOffset
    content.style.translate = `0 ${String(nextOffset)}px`
  }

  function updateSuggestionMaxHeight(): void {
    const anchor = suggestionAnchor.value
    if (!anchor) return
    const anchorRect = anchor.getBoundingClientRect()
    if (anchorRect.height === 0) {
      // jsdom and hidden layout containers don't provide viewport coordinates.
      suggestionMaxHeight.value = DEFAULT_SUGGESTION_HEIGHT
      return
    }
    suggestionMaxHeight.value = suggestionHeightAbove(anchorRect.top)
    resetOffset()
    void nextTick(clampSuggestionIntoViewport)
  }

  function listenToViewport(listen: boolean): void {
    const method = listen ? 'addEventListener' : 'removeEventListener'
    window[method]('resize', updateSuggestionMaxHeight)
    window[method]('scroll', updateSuggestionMaxHeight, true)
    window.visualViewport?.[method]('resize', updateSuggestionMaxHeight)
    window.visualViewport?.[method]('scroll', updateSuggestionMaxHeight)
  }

  function stopObservingSuggestionViewport(): void {
    layout.observer?.disconnect()
    layout.observer = null
    listenToViewport(false)
  }

  function observeSizes(anchor: HTMLElement): void {
    if (typeof ResizeObserver === 'undefined') return
    layout.observer = new ResizeObserver(() => {
      updateSuggestionMaxHeight()
      clampSuggestionIntoViewport()
    })
    layout.observer.observe(anchor)
    const content = suggestionContentElement()
    if (content) layout.observer.observe(content)
  }

  watch(open, async (isOpen) => {
    stopObservingSuggestionViewport()
    if (!isOpen) return
    await nextTick()
    resetOffset()
    updateSuggestionMaxHeight()
    if (suggestionAnchor.value) observeSizes(suggestionAnchor.value)
    listenToViewport(true)
  })

  return {
    suggestionAnchor,
    suggestionMaxHeight,
    clampSuggestionIntoViewport,
    stopObservingSuggestionViewport,
  }
}

function createMentionState() {
  return {
    mentionOpen: ref(false),
    mentionIndex: ref(0),
    mentionQuery: ref(''),
    composerKind: ref<'mention' | 'skill' | null>(null),
    mentionSearchPaths: ref<string[]>([]),
  }
}

type MentionState = ReturnType<typeof createMentionState>

interface SearchState {
  timer: ReturnType<typeof setTimeout> | null
  /** Bumped by every new query; older results are dropped. */
  generation: number
  /** The first query of an open mention runs at once, later ones debounced. */
  started: boolean
  releaseSubscription: (() => void) | null
}

/** Workspace file search behind `@` mentions: the first query at once, then debounced. */
function createFileSearch(
  state: MentionState,
  props: Readonly<ComposerMentionProps>,
  isScheduledTask: ComputedRef<boolean>,
) {
  const fileExplorer = useFileExplorerStore()
  const search: SearchState = {
    timer: null,
    generation: 0,
    started: false,
    releaseSubscription: null,
  }
  const filesWithheld = () => isScheduledTask.value && props.filesAvailable === false

  function clearTimer(): void {
    if (search.timer) {
      clearTimeout(search.timer)
      search.timer = null
    }
  }

  function cancelMentionFileSearch(): void {
    search.generation += 1
    state.mentionSearchPaths.value = []
    search.started = false
    clearTimer()
  }

  async function runMentionFileSearch(workspaceId: string, query: string): Promise<void> {
    const generation = ++search.generation
    if (isScheduledTask.value && !search.releaseSubscription)
      search.releaseSubscription = subscribeToWorkspace(workspaceId)
    try {
      const paths = await fileExplorer.findFiles(workspaceId, query, MENTION_FIND_LIMIT)
      const stale =
        generation !== search.generation ||
        workspaceId !== props.workspaceId ||
        filesWithheld() ||
        state.composerKind.value !== 'mention'
      if (!stale) state.mentionSearchPaths.value = paths
    } catch {
      if (generation === search.generation) state.mentionSearchPaths.value = []
    }
  }

  function scheduleMentionFileSearch(rawQuery: string): void {
    search.generation += 1
    const fileQuery = mentionFileSearchQuery(rawQuery)
    const workspaceId = props.workspaceId
    if (fileQuery === null || !workspaceId || filesWithheld()) {
      state.mentionSearchPaths.value = []
      return
    }
    clearTimer()
    const run = () => {
      void runMentionFileSearch(workspaceId, fileQuery)
    }
    if (!search.started) {
      search.started = true
      run()
      return
    }
    search.timer = setTimeout(run, MENTION_FIND_DEBOUNCE_MS)
  }

  /** Drop the workspace subscription a scheduled-task file search opened. */
  function releaseSubscription(): void {
    search.releaseSubscription?.()
    search.releaseSubscription = null
  }

  return {
    clearTimer,
    cancelMentionFileSearch,
    scheduleMentionFileSearch,
    releaseSubscription,
    /** Forget results and timers of a closed query. */
    resetSearch: (): void => {
      state.mentionSearchPaths.value = []
      search.started = false
      search.generation += 1
      clearTimer()
    },
  }
}

type FileSearch = ReturnType<typeof createFileSearch>

/** The open `@` or `/` query at the caret and choosing one of its candidates. */
function createComposerQuery(
  state: MentionState,
  props: Readonly<ComposerMentionProps>,
  options: ComposerMentionOptions,
  search: FileSearch,
) {
  const { mentionOpen, mentionIndex, mentionQuery, composerKind } = state

  function closeComposerQuery(): void {
    mentionOpen.value = false
    mentionIndex.value = 0
    mentionQuery.value = ''
    composerKind.value = null
    search.resetSearch()
  }

  function openQuery(kind: 'mention' | 'skill', query: string): void {
    composerKind.value = kind
    mentionQuery.value = query
    mentionIndex.value = 0
    mentionOpen.value = true
  }

  function refreshComposerQuery(): void {
    const el = options.editor.value
    if (!el) return
    const cursor = el.cursor()
    const text = el.value()
    const mention = detectMentionQuery(text, cursor)
    if (mention !== null) {
      if (composerKind.value !== 'mention') search.cancelMentionFileSearch()
      openQuery('mention', mention)
      search.scheduleMentionFileSearch(mention)
      return
    }
    // Skills only apply at run start; a steer cannot carry them.
    const slash = options.steering.value ? null : detectSlashQuery(text, cursor)
    if (slash === null) {
      closeComposerQuery()
      return
    }
    if (composerKind.value === 'mention') search.cancelMentionFileSearch()
    openQuery('skill', slash)
  }

  /** The prompt text and caret after inserting `candidate`, or null to just close. */
  function insertion(candidate: MentionCandidate, text: string, cursor: number) {
    if (candidate.kind === 'skill') {
      options.addSkill(candidate.insert)
      return consumeSlashQuery(text, cursor)
    }
    const withheld =
      options.isScheduledTask.value && candidate.kind === 'file' && props.filesAvailable === false
    return withheld ? null : applyMentionCandidate(text, cursor, candidate)
  }

  function chooseMention(candidate: MentionCandidate): void {
    const el = options.editor.value
    if (!el) return
    const next = insertion(candidate, el.value(), el.cursor())
    if (next) options.prompt.value = next.text
    closeComposerQuery()
    if (!next) return
    void nextTick(() => {
      el.focus()
      el.setCursor(next.cursor)
    })
  }

  function requestMentionSelect(candidate: MentionCandidate): void {
    if (props.mentionControlled) {
      options.onSelect(candidate)
      return
    }
    chooseMention(candidate)
  }

  return { closeComposerQuery, refreshComposerQuery, chooseMention, requestMentionSelect }
}

type ComposerQuery = ReturnType<typeof createComposerQuery>

/** Keyboard navigation of the open suggestion list; Enter submits outside it. */
function createKeyboard(
  state: MentionState,
  candidates: Ref<MentionCandidate[]>,
  query: ComposerQuery,
  options: ComposerMentionOptions,
) {
  const { mentionIndex } = state

  /** Handle a key aimed at the open list; false when the key is not one of its keys. */
  function handleListKey(e: KeyboardEvent): boolean {
    const count = candidates.value.length
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      const delta = e.key === 'ArrowDown' ? 1 : -1
      mentionIndex.value = (mentionIndex.value + delta + count) % count
      return true
    }
    const choosing = (e.key === 'Tab' && !e.shiftKey) || e.key === 'Enter'
    const candidate = choosing ? candidates.value[mentionIndex.value] : undefined
    if (candidate) {
      query.requestMentionSelect(candidate)
      return true
    }
    if (e.key !== 'Escape') return false
    e.stopPropagation()
    query.closeComposerQuery()
    return true
  }

  function onPromptKeydown(e: KeyboardEvent): void {
    if (e.isComposing) return
    if (state.mentionOpen.value && candidates.value.length > 0 && handleListKey(e)) {
      e.preventDefault()
      return
    }
    if (e.key === 'Enter' && !e.shiftKey && !options.isScheduledTask.value) {
      e.preventDefault()
      options.submit()
    }
  }

  return { onPromptKeydown }
}

/** Controlled (sheet-stack) mode: the parent mirrors the list and drives the index. */
function watchControlledMode(
  state: MentionState,
  props: Readonly<ComposerMentionProps>,
  candidates: Ref<MentionCandidate[]>,
  options: ComposerMentionOptions,
): void {
  const { mentionOpen, mentionQuery, mentionIndex } = state
  const report = () => {
    options.onChange(mentionOpen.value, mentionQuery.value, candidates.value, mentionIndex.value)
  }
  watch([mentionOpen, mentionQuery, candidates, mentionIndex], () => {
    if (props.mentionControlled) report()
  })
  watch(
    () => props.mentionActiveIndex,
    (index) => {
      if (props.mentionControlled && typeof index === 'number') mentionIndex.value = index
    },
  )
  watch(
    () => props.mentionControlled,
    (controlled) => {
      if (controlled) report()
    },
  )
  watch(candidates, (list) => {
    if (mentionIndex.value >= list.length) mentionIndex.value = Math.max(0, list.length - 1)
  })
}

export function useComposerMentions(
  props: Readonly<ComposerMentionProps>,
  options: ComposerMentionOptions,
) {
  const { isScheduledTask } = options
  const state = createMentionState()
  const { mentionOpen, mentionIndex, mentionQuery, composerKind } = state
  const search = createFileSearch(state, props, isScheduledTask)
  const query = createComposerQuery(state, props, options, search)

  const composerId = useId()
  const activeListboxId = computed(() =>
    composerKind.value === 'skill'
      ? `composer-skills-${composerId}`
      : `composer-mentions-${composerId}`,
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
    const paths = mergeMentionFilePaths(
      state.mentionSearchPaths.value,
      flattenFilePaths(props.files ?? []),
    )
    return filterMentionCandidates(mentionQuery.value, paths)
  })
  const suggestionOpen = computed(
    () => isScheduledTask.value && mentionOpen.value && mentionCandidates.value.length > 0,
  )
  const viewport = createSuggestionViewport(suggestionOpen, activeListboxId)

  watch(
    () => props.filesAvailable,
    (available) => {
      if (!isScheduledTask.value) return
      if (!available) search.cancelMentionFileSearch()
      else if (mentionOpen.value && composerKind.value === 'mention')
        search.scheduleMentionFileSearch(mentionQuery.value)
    },
  )
  watchControlledMode(state, props, mentionCandidates, options)

  return {
    mentionIndex,
    mentionSearchPaths: state.mentionSearchPaths,
    composerKind,
    activeListboxId,
    activeOptionId: computed(() => `${activeListboxId.value}-option-${String(mentionIndex.value)}`),
    suggestionOpen,
    suggestionAnchor: viewport.suggestionAnchor,
    suggestionMaxHeight: viewport.suggestionMaxHeight,
    clampSuggestionIntoViewport: viewport.clampSuggestionIntoViewport,
    mentionCandidates,
    mentionPopupCandidates: computed<MentionCandidate[]>(() =>
      props.mentionControlled ? [] : mentionCandidates.value,
    ),
    ...query,
    ...createKeyboard(state, mentionCandidates, query, options),
    onSuggestionOpenChange: (open: boolean): void => {
      if (!open && mentionOpen.value) query.closeComposerQuery()
    },
    releaseSubscription: search.releaseSubscription,
    dispose: (): void => {
      search.clearTimer()
      viewport.stopObservingSuggestionViewport()
      search.releaseSubscription()
    },
  }
}
