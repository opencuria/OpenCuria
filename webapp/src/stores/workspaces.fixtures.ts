/** Workspace store test data and the mocked workspaces REST API. */
import { vi } from 'vitest'
import type { Workspace } from '@opencuria/client/types/workspaces'
import { buildWorkspace } from '@opencuria/client/types/workspaces.fixtures'

/** A workspace as the store tests start from; `overrides` set what a test checks. */
export function makeWorkspace(overrides: Partial<Workspace> = {}): Workspace {
  return buildWorkspace({
    qemu_disk_size_gb: 50,
    last_activity_at: '2026-03-29T10:00:00.000Z',
    created_at: '2026-03-29T10:00:00.000Z',
    updated_at: '2026-03-29T10:00:00.000Z',
    ...overrides,
  })
}

/**
 * `@/services/workspaces.api` with its mutating and loading calls mocked. Load
 * it from a mock factory: `vi.mock('@/services/workspaces.api', async () =>
 * (await import('@/stores/workspaces.fixtures')).workspacesApiModule())`.
 */
export async function workspacesApiModule() {
  const actual = await vi.importActual<typeof import('@/services/workspaces.api')>(
    '@/services/workspaces.api',
  )
  return {
    ...actual,
    updateWorkspace: vi.fn(),
    getWorkspace: vi.fn(),
    listWorkspaces: vi.fn(),
    recreateWorkspace: vi.fn(),
    deleteWorkspace: vi.fn(),
    createWorkspace: vi.fn(),
    resumeWorkspace: vi.fn(),
  }
}
