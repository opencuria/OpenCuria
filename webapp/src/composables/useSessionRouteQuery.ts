/**
 * The open chat follows the route's `?session=` query and writes it back. A chat
 * the route names opens as soon as the server has listed it.
 */
import { computed, readonly, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { usePolling } from '@/composables/usePolling'
import { useHarnessStore } from '@/stores/harness'
import { useNotificationStore } from '@/stores/notifications'

/** Pause before the chats are asked for again after the server could not list them. */
const RETRY_MS = 5_000

export function useSessionRouteQuery(workspaceId: () => string) {
  const route = useRoute()
  const router = useRouter()
  const harness = useHarnessStore()
  /** The chat the route names while it is not open yet. */
  const awaited = ref<string | null>(null)
  /** The server did not list the chats the last time it was asked. */
  const listFailed = ref(false)

  function named(): string | null {
    const sessionId = route.query['session']
    return typeof sessionId === 'string' && sessionId ? sessionId : null
  }

  function writeQuery(sessionId: string | undefined): void {
    void router.replace({ query: { ...route.query, session: sessionId } })
  }

  function openListed(): void {
    const sessionId = awaited.value
    if (!sessionId || !harness.sessions.some(({ id }) => id === sessionId)) return
    awaited.value = null
    harness.setActiveSession(sessionId)
  }

  const polling = usePolling(async () => {
    const sessionId = awaited.value
    const workspace = workspaceId()
    // The first answer may be one that was on its way before the chat existed.
    for (let answers = 0; answers < 2; answers += 1) {
      const isListed = await harness.fetchSessions(workspace)
      openListed()
      if (awaited.value !== sessionId || workspaceId() !== workspace) return
      listFailed.value = !isListed
      if (!isListed) return
    }
    // The workspace goes on with a new chat.
    useNotificationStore().info('This chat is no longer available.')
    writeQuery(undefined)
  }, RETRY_MS)

  watch(
    named,
    (sessionId) => {
      polling.stop()
      listFailed.value = false
      awaited.value = sessionId === harness.activeSessionId ? null : sessionId
      openListed()
      if (!awaited.value) return
      // The chat that is open still is not the one the user asked for.
      harness.setActiveSession(null)
      polling.start()
    },
    { immediate: true },
  )
  watch(() => harness.sessions, openListed)
  watch(awaited, (sessionId) => {
    if (!sessionId) polling.stop()
  })
  // Name the open chat in the query; leaving it for a new one drops it there.
  watch(
    () => harness.activeSessionId,
    (sessionId, previous) => {
      if (sessionId) {
        awaited.value = null
        if (named() !== sessionId) writeQuery(sessionId)
      } else if (previous && named() === previous) {
        writeQuery(undefined)
      }
    },
    { immediate: true },
  )

  return {
    awaited: readonly(awaited),
    loadFailed: computed(() => awaited.value !== null && listFailed.value),
  }
}
