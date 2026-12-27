/**
 * The signed-in user's recent models, held once for every composer.
 *
 * Read once per composer mount; a successful send updates them at once and
 * saves in the background.
 */

import { ref } from 'vue'

import type { ProviderModel } from '@opencuria/chat-core/harnessModels'
import {
  recentModelEntries,
  recentModelInput,
  recentModelsIn,
  withRecentModel,
  type RecentModelEntry,
} from '@opencuria/chat-core/recentModels'
import { listRecentModels, saveRecentModel } from '@/services/harness.api'
import { providerCatalogContext } from './providerCatalog'

/** In-memory mirror of the server list (single-flight load, shared). */
const entries = ref<RecentModelEntry[]>([])
let inflight: Promise<RecentModelEntry[]> | null = null
let cachedContext = ''

function ensureContext(): void {
  const context = providerCatalogContext()
  if (context === cachedContext) return
  clearRecentModels()
  cachedContext = context
}

/** Load the user's recent models (coalesced); a failure keeps the known ones until the next load. */
export function loadRecentModels(): Promise<RecentModelEntry[]> {
  ensureContext()
  if (inflight == null) {
    const entriesBeforeLoad = entries.value
    const request: Promise<RecentModelEntry[]> = listRecentModels()
      .then((rows) => {
        const loaded = recentModelEntries(Array.isArray(rows) ? rows : [])
        if (inflight === request && entries.value === entriesBeforeLoad) entries.value = loaded
        return inflight === request ? entries.value : loaded
      })
      .catch(() => {
        if (inflight === request) inflight = null
        return entries.value
      })
    inflight = request
  }
  return inflight
}

/** Shared reactive mirror (read-only view for the picker parent). */
export function useRecentModels(): { entries: typeof entries } {
  return { entries }
}

/** Last-used effort for a model id ('' when unknown). */
export function recentEffortFor(modelId: string): string {
  return entries.value.find((entry) => entry.id === modelId)?.effort ?? ''
}

/** The recent models a catalog still offers, newest first. */
export function recentCatalogModels(models: ProviderModel[]): ProviderModel[] {
  return recentModelsIn(models, entries.value)
}

/** Record one usage after a successful send. */
export function recordRecentModelUsage(used: RecentModelEntry): void {
  ensureContext()
  entries.value = withRecentModel(entries.value, used)
  // Fire-and-forget: a failed save must never break sending. The
  // Promise.resolve guard also tolerates mocked clients in tests.
  void Promise.resolve()
    .then(() => saveRecentModel(recentModelInput(used)))
    .catch(() => undefined)
}

/**
 * Forget the recent models held in memory: the auth store calls this when it
 * discards auth state or the signed-in user changes, so no surface shows the
 * previous user's selections before the next load.
 */
export function clearRecentModels(): void {
  entries.value = []
  inflight = null
  cachedContext = ''
}
