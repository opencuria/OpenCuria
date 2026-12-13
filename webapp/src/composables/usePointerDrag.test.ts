import { describe, expect, it, vi } from 'vitest'
import { usePointerDrag } from './usePointerDrag'

function pointer(type: string, handle: Element, init: PointerEventInit = {}): PointerEvent {
  const event = new PointerEvent(type, { cancelable: true, pointerId: 7, ...init })
  Object.defineProperty(event, 'currentTarget', { value: handle })
  return event
}

function captureHandle() {
  const handle = document.createElement('div')
  const captured = new Set<number>()
  handle.setPointerCapture = (id) => captured.add(id)
  handle.releasePointerCapture = (id) => captured.delete(id)
  handle.hasPointerCapture = (id) => captured.has(id)
  return { handle, captured }
}

describe('usePointerDrag', () => {
  it('captures the pointer while dragging and reports moves until release', () => {
    const { handle, captured } = captureHandle()
    const start = vi.fn()
    const move = vi.fn()
    const end = vi.fn()
    const drag = usePointerDrag({ start, move, end })

    drag.onPointerMove(pointer('pointermove', handle))
    expect(move).not.toHaveBeenCalled()

    const down = pointer('pointerdown', handle)
    drag.onPointerDown(down)
    expect(down.defaultPrevented).toBe(true)
    expect(drag.dragging.value).toBe(true)
    expect(captured.has(7)).toBe(true)
    expect(start).toHaveBeenCalledWith(down)

    drag.onPointerMove(pointer('pointermove', handle))
    expect(move).toHaveBeenCalledTimes(1)

    drag.onPointerUp(pointer('pointerup', handle))
    expect(drag.dragging.value).toBe(false)
    expect(captured.has(7)).toBe(false)
    expect(end).toHaveBeenCalledTimes(1)
  })

  it('ignores presses it does not accept', () => {
    const { handle } = captureHandle()
    const drag = usePointerDrag({ accepts: (event) => event.button === 0, move: vi.fn() })
    const down = pointer('pointerdown', handle, { button: 2 })
    drag.onPointerDown(down)
    expect(down.defaultPrevented).toBe(false)
    expect(drag.dragging.value).toBe(false)
  })
})
