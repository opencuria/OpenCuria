/** Workspace processes for the process store and process sheet tests. */
import type { WorkspaceProcess } from '@opencuria/client/types/workspaces'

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
    started_at: '2026-09-06T10:00:00.000Z',
    ended_at: null,
    updated_at: '2026-09-06T10:00:00.000Z',
    ...overrides,
  }
}
