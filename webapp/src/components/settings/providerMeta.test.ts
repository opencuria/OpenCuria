import { describe, expect, it } from 'vitest'
import { Bot, Cloud, Globe, Plug } from '@lucide/vue'
import { PROVIDER_ACCOUNT_PROVIDERS } from '@opencuria/chat-core/providerAccounts'

import { PROVIDER_META, providerMeta } from './providerMeta'

describe('providerMeta', () => {
  it('gives every shared provider its web icon', () => {
    expect(PROVIDER_META.map((meta) => meta.id)).toEqual(
      PROVIDER_ACCOUNT_PROVIDERS.map((info) => info.id),
    )
    expect(providerMeta('openrouter')?.icon).toBe(Globe)
    expect(providerMeta('amazon-bedrock')?.icon).toBe(Cloud)
    expect(providerMeta('openai-compatible')?.icon).toBe(Plug)
    expect(providerMeta('chatgpt')?.icon).toBe(Bot)
  })

  it('keeps the shared metadata and finds nothing without an id', () => {
    const shared = PROVIDER_ACCOUNT_PROVIDERS.find((info) => info.id === 'claude-agent')
    expect(providerMeta('claude-agent')).toMatchObject({ ...shared })
    expect(providerMeta(null)).toBeUndefined()
  })
})
