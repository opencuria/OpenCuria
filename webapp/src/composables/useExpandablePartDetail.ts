/**
 * A transcript row that loads its part's full detail when it opens and
 * keeps the detail pinned while open.
 */
import { computed, ref, watch } from 'vue'
import type { HarnessPart } from '@opencuria/chat-core/harness'
import { useHarnessPartDetail } from '@/lib/harnessPartDetail'

/** `immediate`: a row created open loads at once. */
export function useExpandablePartDetail(part: () => HarnessPart, immediate = false) {
  const open = ref(false)
  const detail = useHarnessPartDetail(computed(part))
  watch(
    open,
    (expanded) => {
      detail.setExpanded(expanded)
      if (expanded) void detail.load()
    },
    { immediate },
  )
  return { open, detailLoading: detail.loading, detailError: detail.error, loadDetail: detail.load }
}
