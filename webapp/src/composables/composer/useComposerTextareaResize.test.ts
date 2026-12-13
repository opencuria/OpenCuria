import { afterEach, assert, describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'
import { useComposerTextareaResize } from './useComposerTextareaResize'

/** Records what it observes and reports widths on demand. */
class ReportingResizeObserver implements ResizeObserver {
  static latest: ReportingResizeObserver | null = null
  readonly observed: Element[] = []
  disconnected = false

  constructor(private readonly callback: ResizeObserverCallback) {
    ReportingResizeObserver.latest = this
  }

  observe(target: Element): void {
    this.observed.push(target)
  }

  unobserve(): void {
    this.observed.length = 0
  }

  disconnect(): void {
    this.disconnected = true
  }

  reportWidth(width: number): void {
    const target = this.observed[0]
    assert.exists(target, 'observed element')
    const entry: ResizeObserverEntry = {
      target,
      contentRect: new DOMRectReadOnly(0, 0, width, 20),
      borderBoxSize: [],
      contentBoxSize: [],
      devicePixelContentBoxSize: [],
    }
    this.callback([entry], this)
  }
}

describe('useComposerTextareaResize', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    ReportingResizeObserver.latest = null
  })

  it('resizes when the editor width changes and stops observing on dispose', () => {
    vi.stubGlobal('ResizeObserver', ReportingResizeObserver)
    const el = document.createElement('div')
    const resize = vi.fn()
    const sizing = useComposerTextareaResize(ref({ resize, el }))

    sizing.observe()
    const observer = ReportingResizeObserver.latest
    assert.exists(observer, 'observer')
    expect(observer.observed).toEqual([el])
    observer.reportWidth(0)
    expect(resize).not.toHaveBeenCalled()
    observer.reportWidth(320)
    expect(resize).toHaveBeenCalledTimes(1)

    sizing.dispose()
    expect(observer.disconnected).toBe(true)
  })

  it('does nothing without an editor element', () => {
    vi.stubGlobal('ResizeObserver', ReportingResizeObserver)
    const sizing = useComposerTextareaResize(ref(null))
    sizing.observe()
    sizing.resize()
    expect(ReportingResizeObserver.latest).toBeNull()
  })
})
