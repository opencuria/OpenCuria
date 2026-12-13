/**
 * Reading a document: text through the editor API; images and PDFs stream from
 * their signed link, other files show a read-only text preview of their first
 * bytes unless they are binary.
 */
import { ApiRequestError } from '@opencuria/client/api'
import {
  canTransferFile,
  TEXT_PREVIEW_MAX_BYTES,
  type WorkspaceFileLink,
} from '@opencuria/chat-core/workspaceFiles'
import { readEditorFile } from '@/services/editor.api'
import { workspaceFiles } from '@/services/workspaceFiles'
import { utf8Size, type EditorDocument } from './model'

/** Opened as previews instead of the text editor. */
const PREVIEW_EXTENSIONS = new Set([
  'png',
  'jpg',
  'jpeg',
  'gif',
  'webp',
  'bmp',
  'ico',
  'tiff',
  'tif',
  'avif',
  'pdf',
])

/** Editor API refusals that fall back to the preview. */
const PREVIEW_ERROR_CODES = new Set(['binary_file', 'file_too_large'])

/** Link kinds that never hold a text preview. */
const STREAMED_KINDS = new Set<WorkspaceFileLink['kind']>(['image', 'pdf', 'video', 'audio'])

interface TextPreview {
  content: string
  previewBytes: number
  truncated: boolean
}

const NO_TEXT: TextPreview = { content: '', previewBytes: 0, truncated: false }

type DocumentRead =
  | { kind: 'text'; content: string; revision: string }
  | { kind: 'preview'; link: WorkspaceFileLink; text: TextPreview | null }

function extensionOf(path: string): string {
  return path.split('.').pop()?.toLowerCase() ?? ''
}

function opensAsPreview(error: unknown): boolean {
  return error instanceof ApiRequestError && PREVIEW_ERROR_CODES.has(error.code)
}

function mayHoldText(link: WorkspaceFileLink): boolean {
  return canTransferFile(link.size) && !STREAMED_KINDS.has(link.kind)
}

/** UTF-8 text without NUL bytes; `stream` tolerates a character cut off at the limit. */
function decodeTextPreview(bytes: Uint8Array, truncated: boolean): TextPreview | null {
  if (bytes.includes(0)) return null
  try {
    const content = new TextDecoder('utf-8', { fatal: true }).decode(bytes, { stream: truncated })
    return { content, previewBytes: bytes.length, truncated }
  } catch {
    // Not UTF-8: keep the binary view.
    return null
  }
}

async function readTextPreview(
  document: EditorDocument,
  signal: AbortSignal,
): Promise<TextPreview | null> {
  const preview = await workspaceFiles().readBytes(document.workspaceId, document.path, {
    maxBytes: TEXT_PREVIEW_MAX_BYTES,
    signal,
  })
  signal.throwIfAborted()
  return decodeTextPreview(preview.bytes, preview.truncated)
}

async function readPreview(document: EditorDocument, signal: AbortSignal): Promise<DocumentRead> {
  const files = workspaceFiles()
  // A reload must see the file as it is now, not a cached link.
  files.forget(document.workspaceId, document.path)
  const link = await files.link(document.workspaceId, document.path, signal)
  signal.throwIfAborted()
  const text = mayHoldText(link) ? await readTextPreview(document, signal) : null
  return { kind: 'preview', link, text }
}

/** Reads a document as it is on disk; rejects when `signal` aborts. */
export async function readDocument(
  document: EditorDocument,
  signal: AbortSignal,
): Promise<DocumentRead> {
  if (PREVIEW_EXTENSIONS.has(extensionOf(document.path))) return readPreview(document, signal)
  try {
    const result = await readEditorFile(document.workspaceId, document.path, signal)
    return { kind: 'text', content: result.content, revision: result.revision }
  } catch (error) {
    if (!opensAsPreview(error)) throw error
    return readPreview(document, signal)
  }
}

function previewMediaType(
  link: WorkspaceFileLink,
  text: TextPreview | null,
): EditorDocument['mediaType'] {
  if (text) return 'text'
  if (!canTransferFile(link.size)) return 'binary'
  return link.kind === 'image' || link.kind === 'pdf' ? link.kind : 'binary'
}

function applyPreview(
  document: EditorDocument,
  link: WorkspaceFileLink,
  text: TextPreview | null,
): void {
  const mediaType = previewMediaType(link, text)
  const shown = text ?? NO_TEXT
  const streamed = mediaType === 'image' || mediaType === 'pdf'
  // A new URL for the same version would only reload the preview and lose its scroll.
  const sameVersion = document.size === link.size && document.modifiedAt === link.modifiedAt
  Object.assign(document, {
    content: shown.content,
    savedContent: shown.content,
    revision: null,
    readOnly: true,
    mediaType,
    mimeType: mediaType === 'text' ? 'text/plain' : link.mimeType,
    contentUrl: streamed ? (sameVersion && document.contentUrl) || link.contentUrl : '',
    modifiedAt: link.modifiedAt,
    size: link.size,
    previewBytes: shown.previewBytes,
    truncated: shown.truncated,
    isBinary: mediaType !== 'text',
  } satisfies Partial<EditorDocument>)
}

function applyText(document: EditorDocument, content: string, revision: string): void {
  const size = utf8Size(content)
  Object.assign(document, {
    content,
    savedContent: content,
    revision,
    size,
    previewBytes: size,
    readOnly: false,
    truncated: false,
    contentUrl: '',
    mediaType: 'text',
    mimeType: 'text/plain',
    isBinary: false,
  } satisfies Partial<EditorDocument>)
}

/** Shows what `readDocument` read. */
export function applyDocumentRead(document: EditorDocument, read: DocumentRead): void {
  if (read.kind === 'text') applyText(document, read.content, read.revision)
  else applyPreview(document, read.link, read.text)
}
