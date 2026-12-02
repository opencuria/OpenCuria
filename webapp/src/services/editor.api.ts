import { get, put } from './api'

/** Complete, untruncated UTF-8 content and a compare-and-swap revision token. */
export interface EditorFileContent {
  path: string
  content: string
  revision: string
  exists?: boolean
}

/** The runner protocol owns the editor payload; the backend passes it through. */
export async function readEditorFile(
  workspaceId: string,
  path: string,
  signal?: AbortSignal,
): Promise<EditorFileContent> {
  return (await get('/workspaces/{workspace_id}/files/content/', {
    path: { workspace_id: workspaceId },
    query: { path },
    signal,
  })) as EditorFileContent
}

export async function saveEditorFile(
  workspaceId: string,
  path: string,
  content: string,
  expectedRevision: string,
): Promise<EditorFileContent> {
  return (await put('/workspaces/{workspace_id}/files/content/', {
    path: { workspace_id: workspaceId },
    body: { path, content, expected_revision: expectedRevision },
  })) as EditorFileContent
}
