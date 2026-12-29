/**
 * Web previews store — the preview of a persistent process next to the chat.
 *
 * The side panel's Preview tab shows one process per workspace in an iframe on
 * the preview's own origin. Opening it assigns the preview and fetches a
 * single-use entry URL; the preview then keeps this browser logged in with a
 * cookie of its own host. The agent's `preview_show` calls arrive here as
 * requests the preview's bridge script outlines.
 */

import { defineStore } from 'pinia'
import { ref } from 'vue'
import type { Preview } from '@opencuria/client/previews'
import { openPreview, previewEntry } from '@/services/previews.api'
import type { PreviewShowRequest } from '@/lib/previewShow'
import { omitKeys } from '@/lib/records'
import { errorMessage } from '@opencuria/client/failures'

/** What the iframe of one process's preview loads. */
export interface PreviewFrame {
  preview: Preview
  /** The entry URL first, then the preview's own URLs. */
  src: string
  /** The path `src` leads to. */
  page: string
  /** Changes whenever the iframe has to load `src` again. */
  revision: number
}

/** The web app's route that logs a browser into a preview at `path` (new tabs). */
export function previewEntryPath(key: string, path: string): string {
  return `/preview/${encodeURIComponent(key)}?path=${encodeURIComponent(path || '/')}`
}

const VIEW_PORT = /^[1-9]\d{0,4}$/

/**
 * The label of `origin` when it shows `preview`: its key for the preview's
 * pages, `<key>-<port>` for a port view (a page of another workspace port on
 * a host of its own, `<key>-<port>.<domain>`); null for every other origin.
 */
export function previewViewLabel(preview: Preview, origin: string): string | null {
  const own = new URL(preview.url)
  if (origin === own.origin) return preview.key
  let other: URL
  try {
    other = new URL(origin)
  } catch {
    return null
  }
  const prefix = `${preview.key}.`
  if (other.protocol !== own.protocol || other.port !== own.port) return null
  if (!own.hostname.startsWith(prefix)) return null
  const domain = own.hostname.slice(preview.key.length)
  const label = other.hostname.endsWith(domain) ? other.hostname.slice(0, -domain.length) : ''
  const port = label.startsWith(`${preview.key}-`) ? label.slice(preview.key.length + 1) : ''
  return VIEW_PORT.test(port) && Number(port) <= 65535 ? label : null
}

function frameKey(workspaceId: string, process: string): string {
  return `${workspaceId}:${process}`
}

export const usePreviewsStore = defineStore('previews', () => {
  /** The process each workspace's Preview tab shows. */
  const selected = ref<Record<string, string>>({})
  const frames = ref<Record<string, PreviewFrame>>({})
  const loading = ref<Record<string, boolean>>({})
  const errors = ref<Record<string, string>>({})
  /** The latest show request per workspace, until its preview took it. */
  const pendingShow = ref<Record<string, PreviewShowRequest>>({})

  function select(workspaceId: string, process: string): void {
    selected.value = { ...selected.value, [workspaceId]: process }
  }

  function frameFor(workspaceId: string, process: string): PreviewFrame | null {
    return frames.value[frameKey(workspaceId, process)] ?? null
  }

  function isLoading(workspaceId: string, process: string): boolean {
    return loading.value[frameKey(workspaceId, process)] === true
  }

  function errorFor(workspaceId: string, process: string): string {
    return errors.value[frameKey(workspaceId, process)] ?? ''
  }

  /** The preview of `process`, opened (and its key assigned) when unknown. */
  async function previewOf(workspaceId: string, process: string): Promise<Preview> {
    return frameFor(workspaceId, process)?.preview ?? openPreview(workspaceId, process)
  }

  /** Log the iframe into the preview of `process` at `path`. */
  async function load(workspaceId: string, process: string, path = '/'): Promise<void> {
    const key = frameKey(workspaceId, process)
    loading.value = { ...loading.value, [key]: true }
    errors.value = { ...errors.value, [key]: '' }
    try {
      const preview = await previewOf(workspaceId, process)
      const entry = await previewEntry(preview.key, path)
      const revision = (frames.value[key]?.revision ?? 0) + 1
      frames.value = { ...frames.value, [key]: { preview, src: entry.url, page: path, revision } }
    } catch (error: unknown) {
      errors.value = { ...errors.value, [key]: errorMessage(error) }
    } finally {
      loading.value = { ...loading.value, [key]: false }
    }
  }

  /**
   * Load `path` of the logged-in preview (its cookie still holds), again or
   * anew, on `origin` when the iframe shows one of its port views.
   */
  function reload(workspaceId: string, process: string, path: string, origin = ''): void {
    const key = frameKey(workspaceId, process)
    const frame = frames.value[key]
    if (!frame) return
    const base = origin && previewViewLabel(frame.preview, origin) ? origin : frame.preview.url
    const page = path || '/'
    // Appended, not resolved: a path like `//host` never leaves the preview.
    const src = new URL(base).origin + page
    const revision = frame.revision + 1
    frames.value = { ...frames.value, [key]: { ...frame, src, page, revision } }
  }

  /** Show the agent's element: its preview becomes the one on screen. */
  function show(workspaceId: string, request: PreviewShowRequest): void {
    select(workspaceId, request.process)
    pendingShow.value = { ...pendingShow.value, [workspaceId]: request }
  }

  /** The pending show request of `process`, handed over once. */
  function takeShow(workspaceId: string, process: string): PreviewShowRequest | null {
    const request = pendingShow.value[workspaceId]
    if (request?.process !== process) return null
    pendingShow.value = omitKeys(pendingShow.value, workspaceId)
    return request
  }

  return {
    selected,
    pendingShow,
    select,
    frameFor,
    isLoading,
    errorFor,
    load,
    reload,
    show,
    takeShow,
  }
})
