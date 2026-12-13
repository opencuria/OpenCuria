import { describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'
import type { MentionCandidate } from '@opencuria/chat-core/harnessMentions'

import { useChatDropZone, useMentionMirror } from './useComposerHost'

/** A drag event carrying `files` (or a non-file payload when none are given). */
function drag(type: string, files?: File[], handled = false): DragEvent {
  // jsdom has no DragEvent or DataTransfer.
  const event = new Event(type, { cancelable: true }) as DragEvent
  if (handled) event.preventDefault()
  Object.defineProperty(event, 'dataTransfer', {
    value: files ? { types: ['Files'], files } : { types: ['text/plain'], files: [] },
  })
  return event
}

const FILE = new File(['x'], 'shot.png')

describe('useChatDropZone', () => {
  it('highlights while files are dragged over and uploads the drop', () => {
    const upload = vi.fn()
    const zone = useChatDropZone(() => true, upload)
    const enter = drag('dragenter', [FILE])
    zone.onDragEnter(enter)
    zone.onDragEnter(drag('dragenter', [FILE]))
    expect(enter.defaultPrevented).toBe(true)
    expect(zone.uploadDragState.value).toEqual({ active: true, uploading: false })
    zone.onDragLeave(drag('dragleave', [FILE]))
    expect(zone.uploadDragState.value.active).toBe(true)
    zone.onDragLeave(drag('dragleave', [FILE]))
    expect(zone.uploadDragState.value.active).toBe(false)
    zone.onDragEnter(drag('dragenter', [FILE]))
    const over = drag('dragover', [FILE])
    zone.onDragOver(over)
    expect(over.defaultPrevented).toBe(true)
    zone.onDrop(drag('drop', [FILE]))
    expect(upload).toHaveBeenCalledWith([FILE])
    expect(zone.uploadDragState.value.active).toBe(false)
  })

  it('ignores non-file drags, handled drops and drops while disabled', () => {
    const upload = vi.fn()
    let enabled = true
    const zone = useChatDropZone(() => enabled, upload)
    zone.onDragEnter(drag('dragenter'))
    expect(zone.uploadDragState.value.active).toBe(false)
    const over = drag('dragover')
    zone.onDragOver(over)
    expect(over.defaultPrevented).toBe(false)
    zone.onDrop(drag('drop'))
    zone.onDrop(drag('drop', [FILE], true))
    zone.onDrop(drag('drop', []))
    enabled = false
    zone.onDragEnter(drag('dragenter', [FILE]))
    expect(zone.uploadDragState.value.active).toBe(false)
    zone.onDrop(drag('drop', [FILE]))
    expect(upload).not.toHaveBeenCalled()
  })
})

describe('useMentionMirror', () => {
  const candidate: MentionCandidate = {
    kind: 'file',
    label: 'a.ts',
    insert: 'file:/workspace/a.ts',
  }
  const candidates = [candidate]

  it('mirrors open suggestions and forwards the choice to the composer', () => {
    const chooseMention = vi.fn()
    const mirror = useMentionMirror(ref({ chooseMention }))
    mirror.handleMentionMirror(true, 'a', candidates, 0)
    expect(mirror.mentionActive.value).toBe(true)
    expect(mirror.mentionCandidates.value).toEqual(candidates)
    mirror.handleMentionHover(2)
    expect(mirror.mentionActiveIndex.value).toBe(2)
    mirror.handleMentionSelect(candidate)
    expect(chooseMention).toHaveBeenCalledWith(candidate)
  })

  it('closes with no or empty suggestions and survives a missing composer', () => {
    const mirror = useMentionMirror(ref(null))
    mirror.handleMentionMirror(true, 'zz', [], 3)
    expect(mirror.mentionActive.value).toBe(false)
    expect(mirror.mentionActiveIndex.value).toBe(3)
    mirror.handleMentionMirror(false, 'a', candidates, 1)
    expect(mirror.mentionCandidates.value).toEqual([])
    expect(mirror.mentionActiveIndex.value).toBe(0)
    mirror.handleMentionSelect(candidate)
  })
})
