/** Keeps the composer editor's height in step with its text and its width. */
import type { Ref } from 'vue'

/** The part of the editor the resizing needs. */
interface ResizableEditor {
  resize(): void
  el: HTMLElement | null
}

export function useComposerTextareaResize(editor: Ref<ResizableEditor | null>) {
  let observer: ResizeObserver | null = null

  function resize(): void {
    editor.value?.resize()
  }

  /** Resize again when the editor's width changes (wrapping changes its height). */
  function observe(): void {
    if (typeof ResizeObserver === 'undefined') return
    const el = editor.value?.el
    if (!el) return
    observer?.disconnect()
    let lastWidth = el.offsetWidth
    observer = new ResizeObserver((entries) => {
      const width = entries[0]?.contentRect.width ?? 0
      if (width === lastWidth) return
      lastWidth = width
      resize()
    })
    observer.observe(el)
  }

  function dispose(): void {
    observer?.disconnect()
    observer = null
  }

  return { resize, observe, dispose }
}
