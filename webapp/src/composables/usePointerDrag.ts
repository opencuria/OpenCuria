import { ref } from 'vue'
import type { Ref } from 'vue'

interface PointerDragHandlers {
  /** Whether a press starts a drag (default: every press). */
  accepts?: (event: PointerEvent) => boolean
  start?: (event: PointerEvent) => void
  move: (event: PointerEvent) => void
  end?: () => void
}

interface PointerDrag {
  dragging: Ref<boolean>
  onPointerDown: (event: PointerEvent) => void
  onPointerMove: (event: PointerEvent) => void
  /** Also the `pointercancel` handler. */
  onPointerUp: (event: PointerEvent) => void
}

/**
 * Drag on a resize handle: the press captures the pointer so moves keep
 * arriving outside the handle, and lifting the pointer releases it.
 */
export function usePointerDrag({ accepts, start, move, end }: PointerDragHandlers): PointerDrag {
  const dragging = ref(false)

  function onPointerDown(event: PointerEvent): void {
    if (accepts && !accepts(event)) return
    event.preventDefault()
    dragging.value = true
    if (event.currentTarget instanceof Element) {
      event.currentTarget.setPointerCapture(event.pointerId)
    }
    start?.(event)
  }

  function onPointerMove(event: PointerEvent): void {
    if (dragging.value) move(event)
  }

  function onPointerUp(event: PointerEvent): void {
    if (!dragging.value) return
    dragging.value = false
    const handle = event.currentTarget
    if (handle instanceof Element && handle.hasPointerCapture(event.pointerId)) {
      handle.releasePointerCapture(event.pointerId)
    }
    end?.()
  }

  return { dragging, onPointerDown, onPointerMove, onPointerUp }
}
