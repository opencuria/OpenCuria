/** The async Clipboard API exists only in secure contexts (the DOM types claim it always does). */
export function asyncClipboard(context: Window): Partial<Clipboard> | undefined {
  return context.navigator.clipboard
}

/** The DOM types claim a body; a document that has not parsed one yet has none. */
function documentBody(document: Document): HTMLElement | null {
  return document.body
}

/**
 * Browser-only writer, independent of UI/stores. Call directly in the user
 * event before unrelated awaits. Once a native write starts it cannot be
 * cancelled; an abort only prevents fallback and stale success feedback.
 */
export async function writeClipboardText(
  text: string,
  signal?: AbortSignal,
  context: Window = window,
): Promise<boolean> {
  if (signal?.aborted) return false
  try {
    const clipboard = asyncClipboard(context)
    if (typeof clipboard?.writeText === 'function') {
      await clipboard.writeText(text)
      return !signal?.aborted
    }
  } catch {
    // A denied Clipboard API write may still allow execCommand. Otherwise the UI
    // supplies a fresh gesture instead of claiming success after an await.
  }
  return !signal?.aborted && copyWithExecCommand(text, context.document)
}

/**
 * Run the copy command on the current selection. Installations served over
 * plain HTTP (`--insecure-http`) have no async Clipboard API, so this is their
 * only clipboard write. Throws where a browser has no `execCommand`.
 */
function runCopyCommand(document: Document): boolean {
  // eslint-disable-next-line @typescript-eslint/no-deprecated -- plain-HTTP clipboard fallback: the async Clipboard API exists only in secure contexts
  return document.execCommand('copy')
}

/**
 * Plain-HTTP execCommand path: no focus transfer outside a menu/dialog's focus
 * scope. Returns false (selection restored) when the command is missing or fails.
 */
export function copyWithExecCommand(text: string, document: Document = window.document): boolean {
  const body = documentBody(document)
  if (!body) return false
  const selection = document.getSelection()
  if (!selection) return false

  const ranges = Array.from({ length: selection.rangeCount }, (_, index) =>
    selection.getRangeAt(index).cloneRange(),
  )
  const span = document.createElement('span')
  span.textContent = text
  span.style.cssText = 'position:fixed;top:0;left:0;opacity:0;white-space:pre;pointer-events:none;'
  let payloadSet = false
  const onCopy = (event: ClipboardEvent): void => {
    if (!event.clipboardData) return
    event.clipboardData.setData('text/plain', text)
    event.preventDefault()
    // Our one-shot handler owns only this command, not subsequent native copy.
    event.stopImmediatePropagation()
    payloadSet = true
  }
  try {
    body.appendChild(span)
    const range = document.createRange()
    range.selectNodeContents(span)
    selection.removeAllRanges()
    selection.addRange(range)
    document.addEventListener('copy', onCopy, true)
    // Some browsers report true without copying the selected content. Require
    // the copy event and explicit payload delivery as well as command success.
    return runCopyCommand(document) && payloadSet
  } catch {
    return false
  } finally {
    document.removeEventListener('copy', onCopy, true)
    span.remove()
    selection.removeAllRanges()
    for (const range of ranges) {
      if (range.commonAncestorContainer.isConnected) selection.addRange(range)
    }
  }
}
