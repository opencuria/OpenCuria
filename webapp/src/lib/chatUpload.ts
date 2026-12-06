/** Browser File and drag/drop transport helpers for workspace chat uploads. */

/** Encode a browser File as base64 (for JSON request bodies). */
export async function fileToBase64(file: File): Promise<string> {
  const buffer = await file.arrayBuffer()
  const bytes = new Uint8Array(buffer)
  let binary = ''
  for (const byte of bytes) {
    binary += String.fromCharCode(byte)
  }
  return btoa(binary)
}

/** True when the drag carries files (used to ignore text selections). */
export function isFileDrag(event: { dataTransfer?: Pick<DataTransfer, 'types'> | null }): boolean {
  const types = event.dataTransfer?.types
  if (!types) return false
  return Array.from(types).includes('Files')
}

/** Extract dropped files; empty for folder drops and non-file drags. */
export function getDroppedFiles(event: {
  dataTransfer?: { files: ArrayLike<File> & Iterable<File> } | null
}): File[] {
  const files = event.dataTransfer?.files
  if (!files || files.length === 0) return []
  return Array.from(files)
}
