import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import { previewEntryPath, usePreviewsStore } from './previews'
import { openPreview, previewEntry } from '@/services/previews.api'

vi.mock('@/services/previews.api', () => ({ openPreview: vi.fn(), previewEntry: vi.fn() }))

const preview = {
  key: 'k3x7',
  url: 'https://k3x7.preview.test/',
  workspace_id: 'ws-1',
  process_id: 'p-1',
  process_name: 'web',
}

describe('previews store', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    vi.mocked(openPreview).mockResolvedValue(preview)
    vi.mocked(previewEntry).mockImplementation((key, path = '/') =>
      Promise.resolve({
        url: `https://${key}.preview.test/__opencuria/auth?path=${path}`,
        expires_in: 60,
      }),
    )
  })

  it('logs the iframe in through a single-use entry URL, then reloads its own URLs', async () => {
    const store = usePreviewsStore()
    await store.load('ws-1', 'web')
    expect(openPreview).toHaveBeenCalledWith('ws-1', 'web')
    expect(store.frameFor('ws-1', 'web')).toEqual({
      preview,
      src: 'https://k3x7.preview.test/__opencuria/auth?path=/',
      revision: 1,
    })
    expect(store.isLoading('ws-1', 'web')).toBe(false)
    store.reload('ws-1', 'web', '/todos?x=1')
    expect(store.frameFor('ws-1', 'web')).toMatchObject({
      src: 'https://k3x7.preview.test/todos?x=1',
      revision: 2,
    })
    // Loading again logs in anew; the preview is known by now.
    await store.load('ws-1', 'web', '/todos')
    expect(openPreview).toHaveBeenCalledTimes(1)
    expect(store.frameFor('ws-1', 'web')?.revision).toBe(3)
    store.reload('ws-1', 'other', '/')
    expect(store.frameFor('ws-1', 'other')).toBeNull()
  })

  it('keeps the error of a preview that cannot open', async () => {
    vi.mocked(openPreview).mockRejectedValueOnce(new Error('Web previews are not set up.'))
    const store = usePreviewsStore()
    await store.load('ws-1', 'web')
    expect(store.errorFor('ws-1', 'web')).toBe('Web previews are not set up.')
    expect(store.frameFor('ws-1', 'web')).toBeNull()
  })

  it('names the entry route of a page for new tabs', () => {
    expect(previewEntryPath('k3x7', '/todos?x=1')).toBe('/preview/k3x7?path=%2Ftodos%3Fx%3D1')
    expect(previewEntryPath('k3x7', '')).toBe('/preview/k3x7?path=%2F')
  })

  it('selects the shown process and hands its request over once', () => {
    const store = usePreviewsStore()
    const request = { process: 'web', selector: '#save', text: '', note: 'Here', path: '' }
    store.show('ws-1', request)
    expect(store.selected['ws-1']).toBe('web')
    expect(store.takeShow('ws-1', 'api')).toBeNull()
    expect(store.takeShow('ws-1', 'web')).toEqual(request)
    expect(store.takeShow('ws-1', 'web')).toBeNull()
  })
})
