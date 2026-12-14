/**
 * Workspace processes and module doubles for the process store and process
 * sheet tests. No double's real module is imported statically, so
 * `vi.mock` factories may load this module.
 */
import { vi } from 'vitest'
import type { WorkspaceProcess } from '@opencuria/client/types/workspaces'

/** `vue-sonner` with silent toasts. */
export const sonnerModule = {
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}

/** `@/services/workspaces.api` with the process endpoints mocked. */
export async function workspacesApiModule() {
  const actual = await vi.importActual<typeof import('@/services/workspaces.api')>(
    '@/services/workspaces.api',
  )
  return {
    ...actual,
    listProcesses: vi.fn(),
    listLiveProcesses: vi.fn(),
    stopProcess: vi.fn(),
    restartProcess: vi.fn(),
    deleteProcess: vi.fn(),
  }
}

/** A running persistent process; tests override what they check. */
export function makeProcess(overrides: Partial<WorkspaceProcess> = {}): WorkspaceProcess {
  return {
    id: 'process-1',
    workspace_id: 'workspace-1',
    name: 'dev-server',
    command: 'npm run dev',
    workdir: '/workspace',
    pid: 4242,
    log_path: '.opencuria/processes/process-1.log',
    status: 'running',
    exit_code: null,
    run_count: 1,
    kind: 'persistent',
    preview_url: null,
    started_at: '2026-09-06T10:00:00.000Z',
    ended_at: null,
    updated_at: '2026-09-06T10:00:00.000Z',
    ...overrides,
  }
}
