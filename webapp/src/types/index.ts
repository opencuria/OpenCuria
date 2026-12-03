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
