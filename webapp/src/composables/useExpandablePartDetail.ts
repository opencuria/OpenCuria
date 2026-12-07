/**
 * A transcript row that loads its part's full detail when it opens and
 * keeps the detail pinned while open.
 */
import { computed, ref, watch } from 'vue'
import type { HarnessPart } from '@opencuria/chat-core/harness'
import { useHarnessPartDetail } from '@/lib/harnessPartDetail'

export function useExpandablePartDetail(part: () => HarnessPart) {
  const open = ref(false)
  const detail = useHarnessPartDetail(computed(part))
  watch(open, (expanded) => {
    detail.setExpanded(expanded)
    if (expanded) void detail.load()
  })
  return { open, detailLoading: detail.loading, detailError: detail.error, loadDetail: detail.load }
}
