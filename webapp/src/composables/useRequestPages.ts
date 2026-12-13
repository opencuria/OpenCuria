import { computed, ref, watch } from 'vue'
import type { ComputedRef, Ref } from 'vue'
import { gateSourceLabel } from '@opencuria/chat-core/harnessSubtaskActivity'

interface GateRequest {
  agent_name?: string | null | undefined
}

interface RequestPages<T> {
  page: Ref<number>
  total: ComputedRef<number>
  /** The request on the current page (null without requests). */
  request: ComputedRef<T | null>
  /** Subagent that asks, when it is not the main agent. */
  sourceLabel: ComputedRef<string | null>
}

/**
 * One open permission or question request per page; the page stays within
 * the list when answered requests leave it.
 */
export function useRequestPages<T extends GateRequest>(requests: () => T[]): RequestPages<T> {
  const page = ref(0)
  const total = computed(() => requests().length)
  const request = computed<T | null>(
    () => requests()[Math.min(page.value, Math.max(total.value - 1, 0))] ?? null,
  )
  const sourceLabel = computed(() => gateSourceLabel(request.value?.agent_name))
  watch(
    requests,
    (list) => {
      if (page.value > list.length - 1) page.value = Math.max(0, list.length - 1)
    },
    { flush: 'sync' },
  )
  return { page, total, request, sourceLabel }
}
