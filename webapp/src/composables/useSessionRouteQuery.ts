/** The open chat follows the route's `?session=` query and writes it back. */
import { watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useHarnessStore } from '@/stores/harness'

export function useSessionRouteQuery(workspaceId: () => string) {
  const route = useRoute()
  const router = useRouter()
  const harness = useHarnessStore()

  /** Open the queried chat when this workspace has it. */
  function applySessionQuery(): void {
    const sessionId = route.query['session']
    if (typeof sessionId !== 'string' || !sessionId) return
    if (harness.sessions.some((session) => session.id === sessionId)) {
      harness.setActiveSession(sessionId)
    }
  }

  /** Name the open chat in the query; a new chat drops it once sessions are loaded. */
  function syncSessionQuery(sessionId: string | null): void {
    const current = typeof route.query['session'] === 'string' ? route.query['session'] : undefined
    if (sessionId) {
      if (current !== sessionId) {
        void router.replace({ query: { ...route.query, session: sessionId } })
      }
      return
    }
    if (!current || harness.sessions.length === 0) return
    const nextQuery = { ...route.query }
    delete nextQuery['session']
    void router.replace({ query: nextQuery })
  }

  watch(
    () => route.query['session'],
    async (sessionId, _previous, onCleanup) => {
      if (typeof sessionId !== 'string' || !sessionId) return
      const run = new AbortController()
      onCleanup(() => {
        run.abort()
      })
      const workspace = workspaceId()
      // Sidebar conversations can be newer than this workspace's session list.
      if (!harness.sessions.some((session) => session.id === sessionId)) {
        await harness.fetchSessions(workspace)
      }
      if (run.signal.aborted || workspaceId() !== workspace) return
      applySessionQuery()
    },
    { immediate: true },
  )

  return { applySessionQuery, syncSessionQuery }
}
