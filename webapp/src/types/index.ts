// ---------------------------------------------------------------------------
// Webapp view types. REST types come from `@opencuria/client/types/*`, which
// alias the generated contract (`contracts/openapi.json`).
// ---------------------------------------------------------------------------

// --- File Explorer ---

export interface FileNode {
  name: string
  path: string
  type: 'file' | 'directory'
  size: number
  children?: FileNode[]
  isExpanded?: boolean
}

// --- Background processes ---

export interface ProcessStatusChangedEvent {
  workspace_id: string
  process_id: string
  status: string
  exit_code: number | null
  pid: number | null
  log_path?: string
  run_count?: number
}

export interface ProcessRemovedEvent {
  workspace_id: string
  process_id: string
}
