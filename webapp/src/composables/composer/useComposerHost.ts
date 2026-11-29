/**
 * What a page hosting the chat composer adds around it: a drop zone over the
 * whole chat column and the mention list mirrored into its sheet stack.
 */
import { computed, ref, type Ref } from 'vue'
import type { MentionCandidate } from '@opencuria/chat-core/harnessMentions'
import { getDroppedFiles, isFileDrag } from '@/lib/chatUpload'

/**
 * Files dropped anywhere over the column upload through the composer and
 * insert `@file:` tokens. Only a subtle composer highlight shows (no
 * overlay); drops are ignored while `enabled` is false.
 */
export function useChatDropZone(enabled: () => boolean, upload: (files: File[]) => void) {
  const dragCounter = ref(0)
  const dragActive = ref(false)
  const uploadDragState = computed(() => ({ active: dragActive.value, uploading: false }))

  function reset(): void {
    dragCounter.value = 0
    dragActive.value = false
  }

  function onDragEnter(event: DragEvent): void {
    if (!enabled() || !isFileDrag(event)) return
    event.preventDefault()
    dragCounter.value += 1
    dragActive.value = true
  }

  function onDragLeave(event: DragEvent): void {
    if (!dragActive.value) return
    event.preventDefault()
    dragCounter.value -= 1
    if (dragCounter.value <= 0) reset()
  }

  function onDragOver(event: DragEvent): void {
    if (!enabled() || !isFileDrag(event)) return
    event.preventDefault()
  }

  function onDrop(event: DragEvent): void {
    // The composer card handles its own drops and stops propagation; if the
    // event still reaches us marked as handled, ignore it to avoid a second
    // upload of the same files (double `@file:` reference).
    if (event.defaultPrevented) return
    const wasActive = dragActive.value
    reset()
    if (!enabled()) return
    // Only handle drops that started inside this zone (prevents double
    // uploads when nested composer handlers also match).
    if (!wasActive && !isFileDrag(event)) return
    event.preventDefault()
    const files = getDroppedFiles(event)
    if (files.length === 0) return
    upload(files)
  }

  return { uploadDragState, onDragEnter, onDragLeave, onDragOver, onDrop }
}

/** The composer's `@`/`/` suggestions, mirrored into the host's sheet stack. */
export function useMentionMirror(
  input: Ref<{ chooseMention: (candidate: MentionCandidate) => void } | null>,
) {
  const mentionActive = ref(false)
  const mentionActiveIndex = ref(0)
  const mentionCandidates = ref<MentionCandidate[]>([])

  function handleMentionMirror(
    open: boolean,
    _query: string,
    candidates: MentionCandidate[],
    index: number,
  ): void {
    mentionCandidates.value = open ? candidates : []
    mentionActiveIndex.value = open ? index : 0
    mentionActive.value = open && candidates.length > 0
  }

  function handleMentionSelect(candidate: MentionCandidate): void {
    input.value?.chooseMention(candidate)
  }

  function handleMentionHover(index: number): void {
    mentionActiveIndex.value = index
  }

  return {
    mentionActive,
    mentionActiveIndex,
    mentionCandidates,
    handleMentionMirror,
    handleMentionSelect,
    handleMentionHover,
  }
}
