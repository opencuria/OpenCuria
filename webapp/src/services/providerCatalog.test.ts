import { afterEach, describe, expect, it, vi } from 'vitest'
import { STORED, writeStored, removeStored } from '@/lib/browserStorage'

import * as harnessApi from '@/services/harness.api'
import type { ProviderModel } from '@opencuria/chat-core/harnessModels'
import {
  invalidateProviderCatalog,
  loadProviderModelsCached,
  loadEngineModelsCached,
  notifyProviderCatalogContextChanged,
} from './providerCatalog'

vi.mock('@/services/harness.api', async () => {
  const actual =
    await vi.importActual<typeof import('@/services/harness.api')>('@/services/harness.api')
  return {
    ...actual,
    listEngineModels: vi.fn(),
  }
})

const listEngineModelsMock = vi.mocked(harnessApi.listEngineModels)

const catalog: ProviderModel[] = [
  {
    id: 'openrouter/think',
    name: 'Think',
    provider: 'openrouter',
    reasoning_efforts: ['high'],
    default_effort: 'high',
    supports_tools: true,
    context_length: 1,
    max_output_tokens: 1,
  },
]

describe('loadProviderModelsCached', () => {
  afterEach(() => {
    invalidateProviderCatalog()
    vi.clearAllMocks()
  })

  it('keys external catalogs by engine, user and organization and invalidates them on account changes', async () => {
    const external = vi.mocked(harnessApi.listEngineModels).mockResolvedValue(catalog)
    writeStored(STORED.user, JSON.stringify({ id: 10 }))
    writeStored(STORED.activeOrganization, 'org-a')
    await Promise.all([loadEngineModelsCached('codex'), loadEngineModelsCached('codex')])
    expect(external).toHaveBeenCalledTimes(1)
    writeStored(STORED.activeOrganization, 'org-b')
    await loadEngineModelsCached('codex')
    writeStored(STORED.user, JSON.stringify({ id: 11 }))
    await loadEngineModelsCached('codex')
    window.dispatchEvent(new Event(harnessApi.HARNESS_ENGINE_CONNECTION_CHANGED_EVENT))
    await loadEngineModelsCached('codex')
    expect(external).toHaveBeenCalledTimes(4)
    external.mockRejectedValueOnce(new Error('Unauthorized'))
    invalidateProviderCatalog()
    await expect(loadEngineModelsCached('codex')).rejects.toThrow('Unauthorized')
    await expect(loadEngineModelsCached('codex')).resolves.toEqual(catalog)
  })

  it('coalesces concurrent callers onto one request', async () => {
    listEngineModelsMock.mockResolvedValue(catalog)
    const [first, second] = await Promise.all([
      loadProviderModelsCached(),
      loadProviderModelsCached(),
    ])
    expect(first).toEqual(catalog)
    expect(second).toEqual(catalog)
    expect(listEngineModelsMock).toHaveBeenCalledTimes(1)
  })

  it('does not reuse cached catalog data after logout or when the active user changes', async () => {
    writeStored(STORED.user, JSON.stringify({ id: 1 }))
    writeStored(STORED.activeOrganization, 'org-a')
    listEngineModelsMock.mockResolvedValue(catalog)
    await loadProviderModelsCached()
    writeStored(STORED.user, JSON.stringify({ id: 2 }))
    await loadProviderModelsCached()
    notifyProviderCatalogContextChanged()
    removeStored(STORED.user)
    await loadProviderModelsCached()
    expect(listEngineModelsMock).toHaveBeenCalledTimes(3)
  })
})
