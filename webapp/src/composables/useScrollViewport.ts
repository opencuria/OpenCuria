/**
 * Scroll metrics of the ScrollArea viewport inside a section root (fallback:
 * the window), for lists that render only the rows in view.
 */
import { ref, type Ref } from 'vue'

/** Assumed viewport height when no layout info exists (e.g. jsdom tests). */
const DEFAULT_VIEWPORT_HEIGHT = 480

export function findScrollViewport(root: HTMLElement | null): HTMLElement | null {
  if (!root) return null
  if (root.dataset['slot'] === 'scroll-area-viewport') return root
  return root.querySelector('[data-slot="scroll-area-viewport"]')
}

export function useScrollViewport(sectionRoot: Ref<HTMLElement | null>) {
  const scrollTop = ref(0)
  const viewportHeight = ref(0)
  const scrollHost = ref<HTMLElement | null>(null)
  const tracking: { cleanup: (() => void) | null } = { cleanup: null }

  function readScrollMetrics(): void {
    const host = scrollHost.value
    scrollTop.value = host ? host.scrollTop : window.scrollY
    viewportHeight.value = host ? host.clientHeight : window.innerHeight
  }

  function onScroll(): void {
    readScrollMetrics()
  }

  function detachScrollTracking(): void {
    tracking.cleanup?.()
    tracking.cleanup = null
  }

  function trackViewport(viewport: HTMLElement): void {
    scrollHost.value = viewport
    viewport.addEventListener('scroll', onScroll, { passive: true })
    const observer =
      typeof ResizeObserver !== 'undefined'
        ? new ResizeObserver(() => {
            readScrollMetrics()
          })
        : null
    observer?.observe(viewport)
    readScrollMetrics()
    tracking.cleanup = () => {
      viewport.removeEventListener('scroll', onScroll)
      observer?.disconnect()
      scrollHost.value = null
    }
  }

  function attachScrollTracking(): void {
    detachScrollTracking()
    readScrollMetrics()
    const viewport = findScrollViewport(sectionRoot.value)
    if (viewport) {
      trackViewport(viewport)
      return
    }
    window.addEventListener('scroll', onScroll, { passive: true })
    tracking.cleanup = () => {
      window.removeEventListener('scroll', onScroll)
    }
  }

  /** The viewport height, or the assumed one while there is no layout. */
  function visibleHeight(): number {
    return viewportHeight.value > 0 ? viewportHeight.value : DEFAULT_VIEWPORT_HEIGHT
  }

  return {
    scrollTop,
    viewportHeight,
    scrollHost,
    visibleHeight,
    readScrollMetrics,
    attachScrollTracking,
    detachScrollTracking,
  }
}
