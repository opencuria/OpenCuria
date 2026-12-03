import { computed, onMounted, ref } from 'vue'
import type { ComputedRef } from 'vue'
import type { ProviderModel } from '@opencuria/chat-core/harnessModels'
import { loadProviderModelsCached } from '@/services/providerCatalog'

/**
 * Models that label runs: the ones the parent passes, otherwise the cached
 * provider catalog, loaded on mount. Without a catalog the labels show the
 * raw model ids, so a failed load leaves the list empty.
 */
export function useModelCatalog(
  given: () => ProviderModel[] | undefined,
): ComputedRef<ProviderModel[]> {
  const catalog = ref<ProviderModel[]>(given() ?? [])
  onMounted(async () => {
    if (given()) return
    try {
      catalog.value = await loadProviderModelsCached()
    } catch {
      catalog.value = []
    }
  })
  return computed(() => given() ?? catalog.value)
}
