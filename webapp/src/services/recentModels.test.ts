/**
 * The shared list of recent models: loading, recording and forgetting it.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { STORED, writeStored, removeStored } from '@/lib/browserStorage'

import {
  loadRecentModels,
  recentCatalogModels,
  recentEffortFor,
  recordRecentModelUsage,
  clearRecentModels,
  useRecentModels,
} from './recentModels'
import * as harnessApi from '@/services/harness.api'
import type { components } from '@opencuria/chat-core/generated/openapi'
import type { ProviderModel } from '@opencuria/chat-core/harnessModels'
import { buildProviderModel } from '@opencuria/chat-core/harnessModels.fixtures'

type RecentModelRow = components['schemas']['RecentModelOut']

vi.mock('@/services/harness.api', async () => {
  const actual =
    await vi.importActual<typeof import('@/services/harness.api')>('@/services/harness.api')
  return { ...actual, listRecentModels: vi.fn(), saveRecentModel: vi.fn() }
})

const listMock = vi.mocked(harnessApi.listRecentModels)
const saveMock = vi.mocked(harnessApi.saveRecentModel)

function catalogModel(id: string): ProviderModel {
  return buildProviderModel({
    id,
    name: id,
    provider: 'openrouter',
    reasoning_efforts: ['low', 'high'],
    default_effort: 'low',
    supports_tools: true,
    context_length: 1000,
    max_output_tokens: 100,
  })
}

describe('recentModels', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    clearRecentModels()
  })

  it('loads the server rows with the effort last used per model', async () => {
    listMock.mockResolvedValue([
      { model: 'b', effort: 'High', harness_id: 'codex', mode: 'plan', last_used_at: '' },
      { model: 'a', effort: '', harness_id: 'native', mode: 'build', last_used_at: '' },
    ])
    const entries = await loadRecentModels()
    expect(entries).toEqual([
      { id: 'b', effort: 'high', harnessId: 'codex', mode: 'plan' },
      { id: 'a', effort: '', harnessId: 'native', mode: 'build' },
    ])
    expect(recentEffortFor('b')).toBe('high')
    expect(recentEffortFor('missing')).toBe('')
  })

  it('keeps only catalog-known models in recency order', async () => {
    listMock.mockResolvedValue([
      { model: 'gone/model', effort: '', harness_id: 'native', mode: 'build', last_used_at: '' },
      { model: 'b', effort: 'high', harness_id: 'native', mode: 'build', last_used_at: '' },
      { model: 'a', effort: 'low', harness_id: 'native', mode: 'build', last_used_at: '' },
    ])
    await loadRecentModels()
    const models = [catalogModel('a'), catalogModel('b'), catalogModel('c')]
    expect(recentCatalogModels(models).map((item) => item.id)).toEqual(['b', 'a'])
  })

  it('records usage optimistically (LRU) and persists fire-and-forget', async () => {
    listMock.mockResolvedValue([
      { model: 'a', effort: 'low', harness_id: 'native', mode: 'build', last_used_at: '' },
    ])
    await loadRecentModels()
    saveMock.mockResolvedValue({
      model: 'b',
      effort: 'high',
      harness_id: 'native',
      mode: 'build',
      last_used_at: '',
    })

    recordRecentModelUsage({ id: 'b', effort: 'high', harnessId: 'claude', mode: 'plan' })
    expect(useRecentModels().entries.value.map((entry) => entry.id)).toEqual(['b', 'a'])
    expect(recentEffortFor('b')).toBe('high')
    await vi.waitFor(() => {
      expect(saveMock).toHaveBeenCalledWith({
        model: 'b',
        effort: 'high',
        harness_id: 'claude',
        mode: 'plan',
      })
    })

    // Save failures never throw (send must not break).
    saveMock.mockRejectedValueOnce(new Error('down'))
    expect(() => {
      recordRecentModelUsage({ id: 'c', effort: '', harnessId: 'native', mode: 'build' })
    }).not.toThrow()
  })

  it('has none when the list cannot load, but keeps what was used meanwhile', async () => {
    listMock.mockRejectedValue(new Error('down'))
    await expect(loadRecentModels()).resolves.toEqual([])
    expect(useRecentModels().entries.value).toEqual([])

    clearRecentModels()
    const loading = loadRecentModels()
    const used = { id: 'new', effort: '', harnessId: 'native', mode: 'build' } as const
    recordRecentModelUsage(used)
    await loading
    expect(useRecentModels().entries.value).toEqual([used])
  })

  it('asks again after a failure', async () => {
    listMock.mockRejectedValueOnce(new Error('down'))
    await loadRecentModels()
    listMock.mockResolvedValue([
      { model: 'a', effort: 'low', harness_id: 'native', mode: 'build', last_used_at: '' },
    ])
    await loadRecentModels()
    await loadRecentModels()
    expect(recentEffortFor('a')).toBe('low')
    expect(listMock).toHaveBeenCalledTimes(2)
  })

  it('does not reuse preferences or pending responses across organizations', async () => {
    let resolveFirst!: (rows: RecentModelRow[]) => void
    listMock.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveFirst = resolve
        }),
    )
    const first = loadRecentModels()
    writeStored(STORED.activeOrganization, 'other-org')
    try {
      listMock.mockResolvedValueOnce([
        { model: 'other', effort: 'low', harness_id: 'native', mode: 'build', last_used_at: '' },
      ])
      await loadRecentModels()
      resolveFirst([
        { model: 'private', effort: 'high', harness_id: 'codex', mode: 'plan', last_used_at: '' },
      ])
      await first
      expect(useRecentModels().entries.value.map((entry) => entry.id)).toEqual(['other'])
    } finally {
      removeStored(STORED.activeOrganization)
    }
  })

  it('keeps a successful send newer than an in-flight preferences load', async () => {
    let resolve!: (rows: RecentModelRow[]) => void
    listMock.mockImplementationOnce(
      () =>
        new Promise((done) => {
          resolve = done
        }),
    )
    const loading = loadRecentModels()
    recordRecentModelUsage({ id: 'new', effort: 'high', harnessId: 'codex', mode: 'plan' })
    resolve([
      { model: 'old', effort: 'low', harness_id: 'native', mode: 'build', last_used_at: '' },
    ])
    await loading
    expect(useRecentModels().entries.value[0]).toMatchObject({
      id: 'new',
      harnessId: 'codex',
      mode: 'plan',
    })
  })
})
