/**
 * The element an agent shows in a web preview (`preview_show`), from the
 * live update of its finished tool call (`display.preview_show`).
 */
import type { HarnessPartDelta } from '@opencuria/chat-core/harness'
import { isRecord } from '@opencuria/chat-core/records'

/** An element the agent shows in a preview (`preview_show`). */
export interface PreviewShowRequest {
  process: string
  selector: string
  text: string
  note: string
  path: string
}

function text(record: Record<string, unknown>, key: string): string {
  const value = record[key]
  return typeof value === 'string' ? value : ''
}

/** The show request of a finished `preview_show` call, else null. */
export function previewShowRequest(delta: HarnessPartDelta): PreviewShowRequest | null {
  if (delta.state !== 'completed') return null
  const shown = delta.display?.['preview_show']
  if (!isRecord(shown)) return null
  const process = text(shown, 'process')
  if (!process) return null
  return {
    process,
    selector: text(shown, 'selector'),
    text: text(shown, 'text'),
    note: text(shown, 'note'),
    path: text(shown, 'path'),
  }
}
