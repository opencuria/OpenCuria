import { ref, onUnmounted, watch, type Ref, type MaybeRef, toValue } from 'vue'

const DEFAULT_INTERVAL_MS = 5000

function pageIsVisible(): boolean {
  return typeof document === 'undefined' || document.visibilityState !== 'hidden'
}

/** One fetch at a time, the next one `intervalMs` after the previous settled. */
class Poller {
  readonly isPolling = ref(false)
  private timer: ReturnType<typeof setTimeout> | null = null
  private inFlight = false
  private runImmediatelyWhenFree = false
  private wasHidden = !pageIsVisible()
  private listening = false
  private disposed = false

  constructor(
    private readonly fetchFn: () => Promise<void>,
    private readonly intervalMs: MaybeRef<number>,
  ) {}

  /** Read fresh: stop() can run while a fetch is awaited. */
  private polling(): boolean {
    return this.isPolling.value
  }

  private clearTimer(): void {
    if (this.timer !== null) {
      clearTimeout(this.timer)
      this.timer = null
    }
  }

  private scheduleNext(): void {
    this.clearTimer()
    if (this.disposed || !this.polling() || !pageIsVisible() || this.inFlight) return
    const delay = toValue(this.intervalMs)
    this.timer = setTimeout(
      () => {
        this.timer = null
        void this.runFetch()
      },
      Number.isFinite(delay) ? Math.max(0, delay) : DEFAULT_INTERVAL_MS,
    )
  }

  /** After a fetch: run the queued one, schedule the next, or rest while hidden or stopped. */
  private settle(): void {
    this.inFlight = false
    if (!this.polling() || !pageIsVisible()) {
      this.runImmediatelyWhenFree = false
    } else if (this.runImmediatelyWhenFree) {
      this.runImmediatelyWhenFree = false
      void this.runFetch()
    } else {
      this.scheduleNext()
    }
  }

  async runFetch(): Promise<void> {
    if (this.disposed || !this.polling() || !pageIsVisible()) return
    if (this.inFlight) {
      this.runImmediatelyWhenFree = true
      return
    }
    this.clearTimer()
    this.inFlight = true
    try {
      await this.fetchFn()
    } catch {
      // A failed poll must not create an unhandled rejection or permanently
      // stop future polls. fetchFn owns presenting its failures (store error
      // state, notifications); the webapp has no console sink.
    } finally {
      this.settle()
    }
  }

  private readonly onVisibilityChange = (): void => {
    if (!this.polling()) return
    if (!pageIsVisible()) {
      this.wasHidden = true
      this.clearTimer()
    } else if (this.wasHidden) {
      this.wasHidden = false
      // Returning to the page refreshes immediately instead of waiting for a
      // possibly stale interval deadline.
      void this.runFetch()
    }
  }

  start(): void {
    if (this.disposed || this.polling()) return
    this.isPolling.value = true
    this.wasHidden = !pageIsVisible()
    if (typeof document !== 'undefined') {
      this.listening = true
      document.addEventListener('visibilitychange', this.onVisibilityChange)
    }
    if (pageIsVisible()) void this.runFetch()
  }

  stop(): void {
    this.isPolling.value = false
    this.runImmediatelyWhenFree = false
    this.clearTimer()
    if (this.listening && typeof document !== 'undefined') {
      document.removeEventListener('visibilitychange', this.onVisibilityChange)
      this.listening = false
    }
  }

  /** Restart the interval without forcing an extra immediate fetch. */
  restart(): void {
    if (this.polling()) this.scheduleNext()
  }

  dispose(): void {
    this.disposed = true
    this.stop()
  }
}

/**
 * Composable for periodic data fetching.
 *
 * Starts with one immediate fetch, then waits `intervalMs` after each fetch
 * settles before starting the next one. This avoids overlapping requests and
 * interval callbacks piling up behind a slow request. Polling pauses while the
 * page is hidden and performs one fresh fetch when it becomes visible again.
 */
export function usePolling(
  fetchFn: () => Promise<void>,
  intervalMs: MaybeRef<number> = DEFAULT_INTERVAL_MS,
): {
  isPolling: Ref<boolean>
  start: () => void
  stop: () => void
  restart: () => void
  refresh: () => void
} {
  const poller = new Poller(fetchFn, intervalMs)
  watch(
    () => toValue(intervalMs),
    () => {
      poller.restart()
    },
  )
  onUnmounted(() => {
    poller.dispose()
  })
  return {
    isPolling: poller.isPolling,
    start: () => {
      poller.start()
    },
    stop: () => {
      poller.stop()
    },
    restart: () => {
      poller.restart()
    },
    /** Fetch now and restart the interval; queued behind a fetch already in flight. */
    refresh: () => {
      if (poller.isPolling.value) void poller.runFetch()
    },
  }
}
