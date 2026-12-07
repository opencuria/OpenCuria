import { beforeEach, describe, expect, it } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import type { AgentConfig } from '@opencuria/chat-core/harnessAgents'
import { useHarnessStore } from '@/stores/harness'

function agentConfig(overrides: Partial<AgentConfig>): AgentConfig {
  return {
    agent: 'build',
    mode: 'primary',
    description: '',
    model: '',
    effort: '',
    inherit_model: false,
    effort_strategy: 'fixed',
    ...overrides,
  }
}

beforeEach(() => {
  setActivePinia(createPinia())
})

describe('harness composer', () => {
  it('prefers the primary config of a mode for its defaults', () => {
    const store = useHarnessStore()
    store.agentConfigs = [
      agentConfig({ agent: 'plan', mode: 'subagent', model: 'sub', effort: 'low' }),
      agentConfig({ agent: 'plan', model: 'primary', effort: 'high' }),
    ]
    expect(store.agentDefault('plan')).toEqual({ model: 'primary', effort: 'high' })
    expect(store.agentDefault('build')).toEqual({ model: '', effort: '' })
  })

  it('applies mode defaults until the user picks a model, and again on reset', () => {
    const store = useHarnessStore()
    store.agentConfigs = [agentConfig({ model: 'default-model', effort: 'medium' })]
    store.ensureComposerDefaults('build')
    expect([store.modelInput, store.effortInput]).toEqual(['default-model', 'medium'])

    store.setComposerModel('picked')
    store.ensureComposerDefaults('build')
    expect(store.modelInput).toBe('picked')
    expect(store.composerDirty).toBe(true)

    store.resetComposer('build')
    expect([store.modelInput, store.composerDirty]).toEqual(['default-model', false])
  })

  it('loads a session selection without marking the composer dirty', () => {
    const store = useHarnessStore()
    store.markComposerDirty()
    store.loadSessionIntoComposer('session-model', 'low')
    expect([store.modelInput, store.effortInput, store.composerDirty]).toEqual([
      'session-model',
      'low',
      false,
    ])
  })
})
