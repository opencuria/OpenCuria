/**
 * Shared provider catalog fetch so chat surfaces reuse one in-flight request.
 */

import { activeOrganizationId, storedUserId } from '@/lib/storedSession'
import { HARNESS_ENGINE_CONNECTION_CHANGED_EVENT, listEngineModels } from '@/services/harness.api'
import type { ProviderModel } from '@opencuria/chat-core/harnessModels'

interface CatalogCacheEntry {
  context: string
  promise: Promise<ProviderModel[]>
}

const cached = new Map<string, CatalogCacheEntry>()

export function providerCatalogContext(): string {
  return `${storedUserId()}:${activeOrganizationId() ?? ''}`
}

/** Load provider models, coalescing concurrent and repeat callers per organization. */
export function loadProviderModelsCached(): Promise<ProviderModel[]> {
  return loadEngineModelsCached('native')
}

export function loadEngineModelsCached(engineId: string): Promise<ProviderModel[]> {
  const context = `${engineId}:${providerCatalogContext()}`
  const existing = cached.get(context)
  if (existing) return existing.promise

  const entry: CatalogCacheEntry = {
    context,
    promise: listEngineModels(engineId),
  }
  cached.set(context, entry)
  entry.promise = entry.promise.catch((error: unknown) => {
    if (cached.get(context) === entry) cached.delete(context)
    throw error
  })
  return entry.promise
}

/** Drop the cached promise so the next load refetches. */
export function invalidateProviderCatalog(): void {
  cached.clear()
}

if (typeof window !== 'undefined') {
  window.addEventListener(HARNESS_ENGINE_CONNECTION_CHANGED_EVENT, invalidateProviderCatalog)
}

/**
 * Clear user-context provider data when auth state is discarded.
 * @internal Exported for its tests.
 */
export function resetProviderCatalogCache(): void {
  cached.clear()
}

/** Refresh mounted chat surfaces after user or organization context changes. */
export function notifyProviderCatalogContextChanged(): void {
  resetProviderCatalogCache()
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new Event(HARNESS_ENGINE_CONNECTION_CHANGED_EVENT))
  }
}
