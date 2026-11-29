import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useImageStore } from './images'

const api = vi.hoisted(() => ({
  listCaptured: vi.fn(),
  listDefinitions: vi.fn(),
  listBuilds: vi.fn(),
}))
vi.mock('@/services/workspaces.api', () => ({
  listCapturedImages: api.listCaptured,
  listImageDefinitions: api.listDefinitions,
  listRunnerImageBuilds: api.listBuilds,
}))

beforeEach(() => {
  vi.clearAllMocks()
  setActivePinia(createPinia())
})

describe('image store', () => {
  it('marks the captured list loaded and keeps its error until a refresh succeeds', async () => {
    const store = useImageStore()
    expect(store.capturedImagesLoaded).toBe(false)
    api.listCaptured.mockRejectedValueOnce(new Error('captured down'))
    await store.fetchCapturedImages()
    expect(store.capturedImagesLoaded).toBe(true)
    expect(store.error).toBe('captured down')

    let resolve!: (images: never[]) => void
    api.listCaptured.mockReturnValueOnce(new Promise((done) => (resolve = done)))
    const retry = store.fetchCapturedImages()
    expect(store.error).toBe('captured down')
    resolve([])
    await retry
    expect(store.error).toBeNull()
  })
})
