import { errorMessage } from '@opencuria/client/failures'
import {
  computed,
  inject,
  onBeforeUnmount,
  provide,
  reactive,
  ref,
  watch,
  type InjectionKey,
  type Ref,
} from 'vue'
import { useAuthStore } from '@/stores/auth'
import { useNotificationStore } from '@/stores/notifications'

export interface AutosaveState {
  saving: boolean
  error: string | null
  dirty: boolean
  valid: boolean
  flush: () => Promise<boolean>
}

const autosaveRegistry: InjectionKey<Set<AutosaveState>> = Symbol('autosaveRegistry')

/** Keep settings open when a pending change cannot be persisted. */
export function provideAutosaveBoundary(): () => Promise<boolean> {
  const entries = new Set<AutosaveState>()
  provide(autosaveRegistry, entries)
  return async () => (await Promise.all([...entries].map((entry) => entry.flush()))).every(Boolean)
}

interface AutosaveOptions {
  source: () => unknown
  dirty: () => boolean
  save: (isCurrent: () => boolean) => Promise<void>
  enabled?: () => boolean
  valid?: () => boolean
  scope?: () => unknown
  errorMessage: string
  delay?: number
}

/** One save at a time; a failed save of the current scope is shown and reported. */
function createSaveRunner(
  options: AutosaveOptions,
  saving: Ref<boolean>,
  error: Ref<string | null>,
) {
  const notifications = useNotificationStore()
  const runner: { running: Promise<boolean> | null } = { running: null }

  function start(isCurrent: () => boolean): Promise<boolean> {
    saving.value = true
    error.value = null
    // Defer execution until `running` is assigned, including synchronous failures.
    const running = Promise.resolve().then(async () => {
      try {
        if (!isCurrent()) return true
        await options.save(isCurrent)
        return true
      } catch (e: unknown) {
        if (isCurrent()) {
          error.value = errorMessage(e, options.errorMessage)
          notifications.error(options.errorMessage, error.value)
        }
        return false
      } finally {
        saving.value = false
        runner.running = null
      }
    })
    runner.running = running
    return running
  }

  return { start, running: () => runner.running }
}

/** Debounce edits, serialize writes, and flush pending changes before leaving. */
export function useAutosave(options: AutosaveOptions): AutosaveState {
  const auth = useAuthStore()
  const registry = inject(autosaveRegistry, null)
  const saving = ref(false)
  const error = ref<string | null>(null)
  const authKey = () => JSON.stringify([auth.user?.id, auth.activeOrganizationId])
  const owner = authKey()
  const enabled = () => owner === authKey() && (options.enabled?.() ?? true)
  const valid = computed(() => options.valid?.() ?? true)
  const dirty = computed(() => enabled() && options.dirty())
  /** Read anew after every await: edits may land while a save runs. */
  const isDirty = () => dirty.value
  const sourceKey = () => JSON.stringify(options.source())
  const scopeKey = () =>
    JSON.stringify([auth.user?.id, auth.activeOrganizationId, options.scope?.()])
  const runner = createSaveRunner(options, saving, error)
  const timing: { timer: ReturnType<typeof setTimeout> | undefined; generation: number } = {
    timer: undefined,
    generation: 0,
  }

  function cancelTimer(): void {
    clearTimeout(timing.timer)
    timing.timer = undefined
  }

  function schedule(): void {
    cancelTimer()
    if (!dirty.value || !valid.value) return
    timing.timer = setTimeout(() => void flush(), options.delay ?? 500)
  }

  /** Wait for the running save; flush again unless it failed or the scope changed. */
  async function flushAfter(running: Promise<boolean>, isCurrent: () => boolean) {
    if (!(await running)) return false
    return isCurrent() ? flush() : true
  }

  async function flush(): Promise<boolean> {
    cancelTimer()
    const context = scopeKey()
    const revision = timing.generation
    const isCurrent = () => context === scopeKey() && revision === timing.generation
    const running = runner.running()
    if (running) return flushAfter(running, isCurrent)
    if (!dirty.value) return true
    if (!valid.value) return false
    const sent = sourceKey()
    const success = await runner.start(isCurrent)
    if (isCurrent() && isDirty() && sourceKey() !== sent) return flush()
    return success && (!isCurrent() || !isDirty())
  }

  watch(
    scopeKey,
    () => {
      timing.generation += 1
      cancelTimer()
      error.value = null
    },
    { flush: 'sync' },
  )
  watch([sourceKey, enabled, () => valid.value], () => {
    error.value = null
    schedule()
  })

  const state: AutosaveState = reactive({ saving, error, dirty, valid, flush })
  registry?.add(state)
  onBeforeUnmount(() => {
    registry?.delete(state)
    // No automatic retry after a known failure; the visible Retry action handles it.
    if (!error.value) void flush()
    else cancelTimer()
  })
  return state
}
