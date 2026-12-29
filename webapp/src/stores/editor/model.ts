/** Editor tabs and documents, and the pure rules that derive what a tab shows. */
import { errorMessage } from '@opencuria/client/failures'
import { ApiRequestError } from '@opencuria/client/api'

type EditorTabKind = 'file' | 'diff' | 'commit'
type EditorMediaType = 'text' | 'image' | 'pdf' | 'binary'

export interface EditorDocument {
  workspaceId: string
  path: string
  content: string
  savedContent: string
  revision: string | null
  loaded: boolean
  loading: boolean
  saving: boolean
  error: string | null
  conflict: boolean
  readOnly: boolean
  mediaType: EditorMediaType
  mimeType: string
  /** Signed URL streaming an image or PDF preview. */
  contentUrl: string
  /** Unix seconds of the previewed version; unchanged files keep their URL. */
  modifiedAt: number
  size: number
  previewBytes: number
  truncated: boolean
  isBinary: boolean
}

export interface EditorTabState {
  id: string
  workspaceId: string
  kind: EditorTabKind
  markdownPreview: boolean
  path: string
  name: string
  repoPath: string | null
  staged: boolean
  commitHash: string | null
  oldPath: string
  documentKey: string | null
  content: string
  originalContent: string
  indexRevision: string | null
  worktreeRevision: string | null
  headRevision: string | null
  loaded: boolean
  loading: boolean
  busy: boolean
  error: string | null
  conflict: boolean
}

/** Document fields a tab shows as they are. */
type DocumentView = Pick<
  EditorDocument,
  | 'revision'
  | 'saving'
  | 'readOnly'
  | 'mediaType'
  | 'mimeType'
  | 'contentUrl'
  | 'size'
  | 'previewBytes'
  | 'truncated'
  | 'isBinary'
>

interface EditorTab extends Omit<EditorTabState, 'documentKey'>, DocumentView {
  savedContent: string
  dirty: boolean
}

/** What a new tab opens; tabs with the same `id` are the same tab. */
export interface TabSpec {
  id: string
  workspaceId: string
  kind: EditorTabKind
  path: string
  repoPath?: string
  staged?: boolean
  commitHash?: string
  oldPath?: string
}

/** A tab without a buffer (staged and commit diffs) shows Git content read-only. */
const NO_DOCUMENT_VIEW: DocumentView = {
  revision: null,
  saving: false,
  readOnly: true,
  mediaType: 'text',
  mimeType: 'text/plain',
  contentUrl: '',
  size: 0,
  previewBytes: 0,
  truncated: false,
  isBinary: false,
}

export function fileErrorMessage(error: unknown): string {
  return errorMessage(error, 'Unable to load the file. Please retry.')
}

export function isStaleDocument(error: unknown): boolean {
  return error instanceof ApiRequestError && error.status === 409 && error.code === 'stale_document'
}

export function documentKey(workspaceId: string, path: string): string {
  return JSON.stringify([workspaceId, path])
}

function absolutePath(repoPath: string, path: string): string {
  return `${repoPath.replace(/\/$/, '')}/${path}`
}

/** The workspace path of the file a diff tab compares, if it belongs to a repository. */
export function worktreePath(tab: Pick<EditorTabState, 'repoPath' | 'path'>): string | null {
  return tab.repoPath ? absolutePath(tab.repoPath, tab.path) : null
}

export function utf8Size(text: string): number {
  return new TextEncoder().encode(text).length
}

export function isDirty(document: EditorDocument): boolean {
  return document.content !== document.savedContent
}

function fileName(path: string): string {
  const name = path.slice(path.lastIndexOf('/') + 1)
  return name || path
}

export function emptyDocument(workspaceId: string, path: string): EditorDocument {
  return {
    workspaceId,
    path,
    content: '',
    savedContent: '',
    revision: null,
    loaded: false,
    loading: false,
    saving: false,
    error: null,
    conflict: false,
    readOnly: false,
    mediaType: 'text',
    mimeType: 'text/plain',
    contentUrl: '',
    modifiedAt: 0,
    size: 0,
    previewBytes: 0,
    truncated: false,
    isBinary: false,
  }
}

/** The path of the shared buffer a tab edits; staged and commit diffs have none. */
export function bufferPath(spec: TabSpec): string | null {
  if (spec.kind === 'commit' || (spec.kind === 'diff' && spec.staged)) return null
  return spec.repoPath ? absolutePath(spec.repoPath, spec.path) : spec.path
}

export function createTabState(spec: TabSpec, key: string | null): EditorTabState {
  return {
    id: spec.id,
    workspaceId: spec.workspaceId,
    kind: spec.kind,
    markdownPreview: true,
    path: spec.path,
    name: fileName(spec.path),
    repoPath: spec.repoPath ?? null,
    staged: spec.staged ?? false,
    commitHash: spec.commitHash ?? null,
    oldPath: spec.oldPath ?? spec.path,
    documentKey: key,
    content: '',
    originalContent: '',
    indexRevision: null,
    worktreeRevision: null,
    headRevision: null,
    loaded: false,
    loading: false,
    busy: false,
    error: null,
    conflict: false,
  }
}

function documentView(document: EditorDocument): DocumentView {
  const { revision, saving, readOnly, mediaType, mimeType, contentUrl } = document
  const { size, previewBytes, truncated, isBinary } = document
  return {
    revision,
    saving,
    readOnly,
    mediaType,
    mimeType,
    contentUrl,
    size,
    previewBytes,
    truncated,
    isBinary,
  }
}

function projectWithoutDocument(tab: EditorTabState): EditorTab {
  return {
    ...tab,
    ...NO_DOCUMENT_VIEW,
    originalContent: tab.kind === 'file' ? '' : tab.originalContent,
    savedContent: tab.content,
    dirty: false,
    loaded: tab.kind === 'file' ? false : tab.loaded,
  }
}

function projectWithDocument(tab: EditorTabState, document: EditorDocument): EditorTab {
  const fileTab = tab.kind === 'file'
  return {
    ...tab,
    ...documentView(document),
    content: document.content,
    originalContent: fileTab ? document.savedContent : tab.originalContent,
    savedContent: document.savedContent,
    dirty: isDirty(document),
    loaded: fileTab ? document.loaded : tab.loaded,
    loading: tab.loading || document.loading,
    error: tab.error ?? document.error,
    conflict: tab.conflict || document.conflict,
  }
}

/** What a tab shows: its own Git content, or the shared buffer it edits. */
export function projectTab(tab: EditorTabState, document: EditorDocument | undefined): EditorTab {
  return document ? projectWithDocument(tab, document) : projectWithoutDocument(tab)
}
