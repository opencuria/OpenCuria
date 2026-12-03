/** JSON shapes the tool detail views read from tool arguments and output. */

/** A plain JSON object (not an array, not null). */
export function isJsonRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

/** Tool output parsed as a JSON object; null for text or any other JSON value. */
export function parseOutputRecord(output: string): Record<string, unknown> | null {
  try {
    const parsed: unknown = JSON.parse(output)
    return isJsonRecord(parsed) ? parsed : null
  } catch {
    // Plain text output: the views show it as text.
    return null
  }
}

/** A memory file reference from the memory tool's arguments or output. */
export interface MemoryEntry {
  path: string
  lineStart?: string | number | undefined
  lineEnd?: string | number | undefined
  note?: string | undefined
}

function lineValue(value: unknown): string | number | undefined {
  return typeof value === 'string' || typeof value === 'number' ? value : undefined
}

function memoryEntry(item: unknown): MemoryEntry[] {
  if (!isJsonRecord(item)) return []
  const path = item['path']
  if (typeof path !== 'string' || !path.trim()) return []
  const note = item['note']
  return [
    {
      path,
      lineStart: lineValue(item['lineStart']),
      lineEnd: lineValue(item['lineEnd']),
      note: typeof note === 'string' ? note : undefined,
    },
  ]
}

/** The entries of a memory list; items without a path are skipped. */
export function memoryEntries(value: unknown): MemoryEntry[] {
  return Array.isArray(value) ? value.flatMap(memoryEntry) : []
}
