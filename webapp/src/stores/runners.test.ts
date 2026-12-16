import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { Runner } from '@opencuria/client/types/runners'
import { useRunnerStore } from './runners'
import { ApiRequestError } from '@opencuria/client/api'
import { present } from '@/components/queries.fixtures'

const api = vi.hoisted(() => ({
  list: vi.fn(),
  create: vi.fn(),
  update: vi.fn(),
  rotate: vi.fn(),
  remove: vi.fn(),
}))
const notifications = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }))
vi.mock('@/services/runners.api', () => ({
  listRunners: api.list,
  createRunner: api.create,
  updateRunner: api.update,
  rotateRunnerToken: api.rotate,
  deleteRunner: api.remove,
}))
vi.mock('./notifications', () => ({ useNotificationStore: () => notifications }))

beforeEach(() => {
  vi.clearAllMocks()
  setActivePinia(createPinia())
})

describe('runner store', () => {
  it('keeps an error visible during a retry and clears it only on success', async () => {
    const store = useRunnerStore()
    api.list.mockRejectedValueOnce(new Error('backend down'))
    await store.fetchRunners()
    expect(store.error).toBe('backend down')
    expect(store.loaded).toBe(true)

    let resolve!: (runners: never[]) => void
    api.list.mockReturnValueOnce(new Promise((done) => (resolve = done)))
    const retry = store.fetchRunners()
    expect(store.error).toBe('backend down')
    resolve([])
    await retry
    expect(store.error).toBeNull()
  })

  it('shows a runner offline once its token is rotated', async () => {
    const store = useRunnerStore()
    store.runners = [{ id: 'r1', status: 'online' } as Runner]
    const result = { id: 'r1', name: '', api_token: 'new', control_plane_version: '' }
    api.rotate.mockResolvedValueOnce(result)

    await expect(store.rotateRunnerToken('r1')).resolves.toEqual(result)
    expect(present(store.runners[0]).status).toBe('offline')
  })

  it('keeps a runner the server refused to delete and says why', async () => {
    const store = useRunnerStore()
    store.runners = [{ id: 'r1' } as Runner, { id: 'r2' } as Runner]
    api.remove.mockRejectedValueOnce(new Error('This runner hosted workspaces'))
    await expect(store.deleteRunner('r1')).resolves.toBe(false)
    expect(store.runners.map((r) => r.id)).toEqual(['r1', 'r2'])
    expect(notifications.error).toHaveBeenCalledWith(
      'Runner not deleted',
      'This runner hosted workspaces',
    )

    api.remove.mockResolvedValueOnce(undefined)
    await expect(store.deleteRunner('r1')).resolves.toBe(true)
    expect(store.runners.map((r) => r.id)).toEqual(['r2'])
  })

  it('registers an instance runner only when asked to', async () => {
    const store = useRunnerStore()
    api.list.mockResolvedValue([])
    api.create.mockResolvedValue({ id: 'r1', name: 'edge', api_token: 't' })
    await store.createRunner('edge')
    await store.createRunner('edge', true)
    expect(api.create.mock.calls).toEqual([
      [{ name: 'edge', instance: false }],
      [{ name: 'edge', instance: true }],
    ])
  })

  it('moves a runner to the instance and says why the server refused a move back', async () => {
    const store = useRunnerStore()
    const shared = { id: 'r1', organization_id: null } as Runner
    api.update.mockResolvedValueOnce(shared)
    api.list.mockResolvedValueOnce([shared])
    await expect(store.setRunnerInstance('r1', true)).resolves.toBe(true)
    expect(api.update).toHaveBeenCalledWith('r1', { instance: true })
    expect(store.runners).toEqual([shared])

    api.update.mockRejectedValueOnce(
      new ApiRequestError(409, 'Other organizations still use this runner.', 'runner_in_use'),
    )
    await expect(store.setRunnerInstance('r1', false)).resolves.toBe(false)
    expect(api.list).toHaveBeenCalledOnce()
    expect(notifications.error).toHaveBeenCalledWith(
      'Runner not moved',
      'Other organizations still use this runner.',
    )
  })
})
