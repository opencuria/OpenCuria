/**
 * Test doubles for the observers jsdom lacks. `vi.stubGlobal('ResizeObserver',
 * FakeResizeObserver)` (or `FakeIntersectionObserver`) installs one; tests read
 * `FakeIntersectionObserver.instances` and report intersections with `fire`.
 */

/** An empty rectangle (jsdom does no layout). */
function rect(): DOMRectReadOnly {
  return new DOMRectReadOnly(0, 0, 0, 0)
}

/** Records observed elements and never reports (jsdom does no layout). */
export class FakeResizeObserver implements ResizeObserver {
  private readonly observed = new Set<Element>()

  observe(target: Element): void {
    this.observed.add(target)
  }

  unobserve(target: Element): void {
    this.observed.delete(target)
  }

  disconnect(): void {
    this.observed.clear()
  }
}

export class FakeIntersectionObserver implements IntersectionObserver {
  static instances: FakeIntersectionObserver[] = []
  readonly root = null
  readonly rootMargin = '0px'
  readonly thresholds: readonly number[] = []
  readonly observed = new Set<Element>()

  constructor(private readonly callback: IntersectionObserverCallback) {
    FakeIntersectionObserver.instances.push(this)
  }

  observe(target: Element): void {
    this.observed.add(target)
  }

  unobserve(target: Element): void {
    this.observed.delete(target)
  }

  disconnect(): void {
    this.observed.clear()
  }

  takeRecords(): IntersectionObserverEntry[] {
    return []
  }

  /** Report whether each observed element intersects the viewport. */
  fire(isIntersecting: boolean): void {
    const entries = [...this.observed].map(
      (target): IntersectionObserverEntry => ({
        target,
        isIntersecting,
        intersectionRatio: isIntersecting ? 1 : 0,
        boundingClientRect: rect(),
        intersectionRect: rect(),
        rootBounds: null,
        time: 0,
      }),
    )
    this.callback(entries, this)
  }
}
