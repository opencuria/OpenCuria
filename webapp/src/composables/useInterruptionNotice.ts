import { onScopeDispose, readonly, ref } from 'vue'

/** Shorter interruptions are not worth a word. */
const NOTICE_AFTER_MS = 1_000

/** Whether to say that a connection is away: only once it has been for a while. */
export function useInterruptionNotice() {
  const shown = ref(false)
  let timer: ReturnType<typeof setTimeout> | undefined

  function setAway(away: boolean): void {
    clearTimeout(timer)
    if (!away) shown.value = false
    else
      timer = setTimeout(() => {
        shown.value = true
      }, NOTICE_AFTER_MS)
  }

  onScopeDispose(() => {
    clearTimeout(timer)
  })
  return { shown: readonly(shown), setAway }
}
