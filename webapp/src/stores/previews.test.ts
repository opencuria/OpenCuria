import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import { previewEntryPath, previewViewLabel, usePreviewsStore } from './previews'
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
      page: '/',
      revision: 1,
    })
    expect(store.isLoading('ws-1', 'web')).toBe(false)
    store.reload('ws-1', 'web', '/todos?x=1')
    expect(store.frameFor('ws-1', 'web')).toMatchObject({
      src: 'https://k3x7.preview.test/todos?x=1',
      page: '/todos?x=1',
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

  it.each([
    ['https://k3x7.preview.test', 'k3x7'],
    ['https://k3x7-8000.preview.test', 'k3x7-8000'],
    ['https://k3x7-65535.preview.test', 'k3x7-65535'],
    ['https://k3x7-65536.preview.test', null],
    ['https://k3x7-08000.preview.test', null],
    ['http://k3x7-8000.preview.test', null],
    ['https://k3x7-8000.preview.test:8443', null],
    ['https://other-8000.preview.test', null],
    ['https://k3x7-8000.evil.test', null],
    ['https://evil.test', null],
    ['null', null],
  ])('knows the origins of the preview and its port views (%s)', (origin, label) => {
    expect(previewViewLabel(preview, origin)).toBe(label)
  })

  it('has no port views on preview ports (port mode)', () => {
    const ported = { ...preview, url: 'http://10.0.0.5:8100/' }
    expect(previewViewLabel(ported, 'http://10.0.0.5:8100')).toBe('k3x7')
    expect(previewViewLabel(ported, 'http://k3x7-8000.10.0.0.5:8100')).toBeNull()
  })

  it('reloads a port view on its own origin', async () => {
    const store = usePreviewsStore()
    await store.load('ws-1', 'web')
    store.reload('ws-1', 'web', '/admin/', 'https://k3x7-8000.preview.test')
    expect(store.frameFor('ws-1', 'web')?.src).toBe('https://k3x7-8000.preview.test/admin/')
    store.reload('ws-1', 'web', '/x', 'https://evil.test')
    expect(store.frameFor('ws-1', 'web')?.src).toBe('https://k3x7.preview.test/x')
  })

  it.each(['//evil.test/x', '/\\evil.test/x', '/\t/evil.test/x'])(
    'never leaves the preview for a path like %j',
    async (path) => {
      const store = usePreviewsStore()
      await store.load('ws-1', 'web')
      store.reload('ws-1', 'web', path)
      const src = store.frameFor('ws-1', 'web')?.src ?? ''
      expect(new URL(src).origin).toBe('https://k3x7.preview.test')
    },
  )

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
