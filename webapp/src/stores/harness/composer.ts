/** Composer selection of the harness store: model and effort, defaulted per agent mode. */

import type { HarnessSessionMode } from '@opencuria/chat-core/harness'
import {
  resolveCatalogModel,
  snapEffort,
  type ProviderModel,
} from '@opencuria/chat-core/harnessModels'
import { loadAgentConfigsCached } from '@/services/agentConfigs'
import type { HarnessState } from './state'

export function createComposer(state: HarnessState) {
  const { modelInput, effortInput, agentConfigs, composerDirty } = state

  // Load agent configs (cached); failures yield [].
  async function loadAgentConfigs(): Promise<void> {
    try {
      agentConfigs.value = await loadAgentConfigsCached()
    } catch {
      agentConfigs.value = []
    }
  }

  // Agent default {model, effort} for a mode.
  function agentDefault(mode: HarnessSessionMode): { model: string; effort: string } {
    const found =
      agentConfigs.value.find((item) => item.agent === mode && item.mode === 'primary') ??
      agentConfigs.value.find((item) => item.agent === mode)
    return { model: found?.model ?? '', effort: found?.effort ?? '' }
  }

  // Apply mode defaults unless the user customized the composer.
  function ensureComposerDefaults(mode: HarnessSessionMode, catalog: ProviderModel[] = []): void {
    if (composerDirty.value) return
    const defaults = agentDefault(mode)
    modelInput.value = defaults.model
    const catalogModel = resolveCatalogModel(catalog, defaults.model)
    effortInput.value = catalogModel ? snapEffort(catalogModel, defaults.effort) : defaults.effort
  }

  // Manual model change.
  function setComposerModel(v: string): void {
    modelInput.value = v
    composerDirty.value = true
  }

  // Manual effort change.
  function setComposerEffort(v: string): void {
    effortInput.value = v
    composerDirty.value = true
  }

  // Mark dirty without changing values (child-driven updates).
  function markComposerDirty(): void {
    composerDirty.value = true
  }

  // Load session values into the composer; resets dirty.
  function loadSessionIntoComposer(model: string, effort: string): void {
    modelInput.value = model
    effortInput.value = effort
    composerDirty.value = false
  }

  // Force-apply mode defaults (clears dirty first).
  function resetComposer(mode: HarnessSessionMode, catalog: ProviderModel[] = []): void {
    composerDirty.value = false
    ensureComposerDefaults(mode, catalog)
  }

  return {
    loadAgentConfigs,
    agentDefault,
    ensureComposerDefaults,
    setComposerModel,
    setComposerEffort,
    markComposerDirty,
    loadSessionIntoComposer,
    resetComposer,
  }
}
