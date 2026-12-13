/**
 * A transcript row that loads its part's full detail when it opens and
 * keeps the detail pinned while open.
 */
import { computed, ref, watch } from 'vue'
import type { HarnessPart } from '@opencuria/chat-core/harness'
import { useHarnessPartDetail } from '@/lib/harnessPartDetail'

interface ExpandablePartDetailOptions {
  /** Load again when an open row's part completes or fails: its detail is final then. */
  reloadWhenSettled?: boolean
}

export function useExpandablePartDetail(
  part: () => HarnessPart,
  options: ExpandablePartDetailOptions = {},
) {
  const open = ref(false)
  const detail = useHarnessPartDetail(computed(part))
  watch(open, (expanded) => {
    detail.setExpanded(expanded)
    if (expanded) void detail.load()
  })
  if (options.reloadWhenSettled) {
    watch(
      () => part().state,
      (state) => {
        if (open.value && (state === 'completed' || state === 'error')) void detail.load()
      },
    )
  }
  return { open, detailLoading: detail.loading, detailError: detail.error, loadDetail: detail.load }
}
