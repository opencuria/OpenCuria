/** Elements that take what the user types: fields, editors and embedded desktops. */
const FIELDS = 'input, textarea, select, iframe, [contenteditable]:not([contenteditable="false"])'

/**
 * Whether the user types somewhere else than in `host`. An answer that took a
 * while must not take the focus then: the rest of the words would land in it.
 */
export function isTypingOutside(host: Element | null | undefined): boolean {
  const field = document.activeElement
  return Boolean(field?.matches(FIELDS) && !host?.contains(field))
}
