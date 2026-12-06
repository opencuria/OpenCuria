/** Monaco and Git use different conventions for empty and inclusive line ranges. */
export interface MonacoLineChange {
  originalStartLineNumber: number
  originalEndLineNumber: number
  modifiedStartLineNumber: number
  modifiedEndLineNumber: number
}

export interface MonacoLineSelection {
  side: 'original' | 'modified'
  startLine: number
  endLine: number
}

/** One-based, half-open ranges; an insertion/deletion has an empty side. */
export interface MonacoChangeRange {
  originalStart: number
  originalEnd: number
  modifiedStart: number
  modifiedEnd: number
  selection?: MonacoLineSelection
  additionalChanges?: MonacoChangeRange[]
}

export function monacoChangeRange(change: MonacoLineChange): MonacoChangeRange {
  return {
    originalStart:
      change.originalEndLineNumber === 0
        ? change.originalStartLineNumber + 1
        : change.originalStartLineNumber,
    originalEnd:
      change.originalEndLineNumber === 0
        ? change.originalStartLineNumber + 1
        : change.originalEndLineNumber + 1,
    modifiedStart:
      change.modifiedEndLineNumber === 0
        ? change.modifiedStartLineNumber + 1
        : change.modifiedStartLineNumber,
    modifiedEnd:
      change.modifiedEndLineNumber === 0
        ? change.modifiedStartLineNumber + 1
        : change.modifiedEndLineNumber + 1,
  }
}

export function monacoSelectionOverlaps(
  range: MonacoChangeRange,
  selection: MonacoLineSelection,
): boolean {
  const start = selection.side === 'original' ? range.originalStart : range.modifiedStart
  const end = selection.side === 'original' ? range.originalEnd : range.modifiedEnd
  // Empty-side deletions/insertions are anchored immediately after the preceding line.
  return start === end
    ? selection.startLine <= Math.max(1, start - 1) && selection.endLine > Math.max(1, start - 1)
    : selection.startLine < end && selection.endLine > start
}

function selectedRange(range: MonacoChangeRange): MonacoChangeRange | null {
  const selection = range.selection
  if (!selection) return range
  if (!monacoSelectionOverlaps(range, selection)) return null
  const originalSide = selection.side === 'original'
  const start = originalSide ? range.originalStart : range.modifiedStart
  const end = originalSide ? range.originalEnd : range.modifiedEnd
  if (start === end) return range
  const selectedStart = Math.max(start, selection.startLine)
  const selectedEnd = Math.min(end, selection.endLine)
  const otherStart = originalSide ? range.modifiedStart : range.originalStart
  const otherEnd = originalSide ? range.modifiedEnd : range.originalEnd
  // Align replacements by line position. Selecting the final replacement line
  // also includes any excess removed lines (and vice versa in the original pane).
  const mappedStart = Math.min(otherEnd, otherStart + selectedStart - start)
  const mappedEnd =
    selectedEnd === end ? otherEnd : Math.min(otherEnd, otherStart + selectedEnd - start)
  return originalSide
    ? {
        originalStart: selectedStart,
        originalEnd: selectedEnd,
        modifiedStart: mappedStart,
        modifiedEnd: mappedEnd,
      }
    : {
        originalStart: mappedStart,
        originalEnd: mappedEnd,
        modifiedStart: selectedStart,
        modifiedEnd: selectedEnd,
      }
}

function fileLines(text: string): string[] {
  if (!text) return []
  const lines = text.split('\n')
  if (text.endsWith('\n')) lines.pop()
  return lines
}

type PatchOperation = 'stage' | 'discard' | 'unstage'

/** Both file versions and the operation Git applies the patch with. */
interface PatchSource {
  original: string
  modified: string
  operation: PatchOperation
}

/** Selected lines of one side, from its clamped 1-based start. */
interface HunkSide {
  start: number
  lines: string[]
  /** The lines end the file and the file has no final newline. */
  noNewline: boolean
}

const NO_NEWLINE = '\\ No newline at end of file'

/**
 * Build a headerless Git patch for a hunk or selected replacement lines.
 * Coordinates are based on the side Git will apply to, accounting for only
 * selected changes. The server supplies trusted file headers and applies
 * context-free hunks with --unidiff-zero.
 */
export function buildMonacoChangePatch(
  original: string,
  modified: string,
  change: MonacoChangeRange,
  operation: PatchOperation = 'stage',
): string | null {
  const { additionalChanges, ...first } = change
  const source = { original, modified, operation }
  let delta = 0
  const patches = [first, ...(additionalChanges ?? [])]
    .map((item) => {
      const result = buildHunk(source, item, delta)
      if (result) delta += result.delta
      return result?.patch
    })
    .filter((patch): patch is string => Boolean(patch))
  return patches.length ? patches.join('') : null
}

/** Lines `[start, end)` of `text`, clamped to the file. */
function hunkSide(text: string, start: number, end: number): HunkSide {
  const all = fileLines(text)
  const first = Math.min(all.length + 1, start)
  const last = Math.min(all.length + 1, end)
  const lines = all.slice(first - 1, last - 1)
  const noNewline = lines.length > 0 && last === all.length + 1 && !text.endsWith('\n')
  return { start: first, lines, noNewline }
}

function sideLines(prefix: '-' | '+', side: HunkSide): string[] {
  return side.lines.flatMap((line, index) =>
    side.noNewline && index === side.lines.length - 1
      ? [`${prefix}${line}`, NO_NEWLINE]
      : [`${prefix}${line}`],
  )
}

/** Coordinates are based on the side Git applies to, shifted by earlier selected changes. */
function hunkHeader(
  removed: HunkSide,
  added: HunkSide,
  operation: PatchOperation,
  previousDelta: number,
): string {
  const oldCoordinate = operation === 'stage' ? removed.start : added.start - previousDelta
  const newCoordinate = operation === 'stage' ? removed.start + previousDelta : added.start
  const oldFrom = removed.lines.length ? oldCoordinate : oldCoordinate - 1
  const newFrom = added.lines.length ? newCoordinate : newCoordinate - 1
  return `@@ -${String(oldFrom)},${String(removed.lines.length)} +${String(newFrom)},${String(added.lines.length)} @@`
}

function buildHunk(
  source: PatchSource,
  change: MonacoChangeRange,
  previousDelta: number,
): { patch: string; delta: number } | null {
  const range = selectedRange(change)
  if (!range) return null
  const removed = hunkSide(source.original, range.originalStart, range.originalEnd)
  const added = hunkSide(source.modified, range.modifiedStart, range.modifiedEnd)
  if (!removed.lines.length && !added.lines.length) return null
  const unchanged = removed.lines.join('\n') === added.lines.join('\n')
  if (unchanged && removed.noNewline === added.noNewline) return null
  const lines = [
    hunkHeader(removed, added, source.operation, previousDelta),
    ...sideLines('-', removed),
    ...sideLines('+', added),
  ]
  return { patch: `${lines.join('\n')}\n`, delta: added.lines.length - removed.lines.length }
}
