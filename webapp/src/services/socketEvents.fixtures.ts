import { ref } from 'vue'

/**
 * Stands in for `@/services/socket` in tests of views that only listen:
 * `vi.mock('@/services/socket', async () =>
 *   (await import('@/services/socketEvents.fixtures')).socketModule())`.
 */
type Listener = (data: unknown) => void

const RECONNECTED = 'reconnected'
const isConnected = ref(true)
const listeners = new Map<string, Set<Listener>>()

function listen(event: string, listener: Listener): () => void {
  const all = listeners.get(event) ?? new Set()
  listeners.set(event, all.add(listener))
  return () => all.delete(listener)
}

export function socketModule() {
  return {
    isConnected,
    onEvent: listen,
    onReconnect: (listener: () => void) => listen(RECONNECTED, listener),
  }
}

/** Deliver a server event to everything that listens now. */
export function serverSends(event: string, data: unknown): void {
  for (const listener of [...(listeners.get(event) ?? [])]) listener(data)
}

/** The realtime connection is lost. */
export function serverLeaves(): void {
  isConnected.value = false
}

/** The realtime connection is back after an interruption. */
export function serverReturns(): void {
  isConnected.value = true
  serverSends(RECONNECTED, undefined)
}
