import { isRecord } from '@opencuria/chat-core/records'
import { get, put } from './api'

/** Complete, untruncated UTF-8 content and a compare-and-swap revision token. */
export interface EditorFileContent {
  path: string
  content: string
  revision: string
  exists?: boolean
}

/**
 * The editor payload as the runner protocol defines it; the backend passes it
 * through untyped, so the client checks it at this boundary.
 */
function editorFileContent(body: unknown): EditorFileContent {
  if (!isRecord(body)) throw new Error('Unexpected editor file response')
  const { path, content, revision, exists } = body
  if (typeof path !== 'string' || typeof content !== 'string' || typeof revision !== 'string')
    throw new Error('Unexpected editor file response')
  if (exists !== undefined && typeof exists !== 'boolean')
    throw new Error('Unexpected editor file response')
  return { path, content, revision, ...(exists === undefined ? {} : { exists }) }
}

/** The runner protocol owns the editor payload; the backend passes it through. */
export async function readEditorFile(
  workspaceId: string,
  path: string,
  signal?: AbortSignal,
): Promise<EditorFileContent> {
  const body = await get('/workspaces/{workspace_id}/files/content/', {
    path: { workspace_id: workspaceId },
    query: { path },
    signal,
  })
  return editorFileContent(body)
}

export async function saveEditorFile(
  workspaceId: string,
  path: string,
  content: string,
  expectedRevision: string,
): Promise<EditorFileContent> {
  const body = await put('/workspaces/{workspace_id}/files/content/', {
    path: { workspace_id: workspaceId },
    body: { path, content, expected_revision: expectedRevision },
  })
  return editorFileContent(body)
}
