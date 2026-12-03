/** Secret-free reports of script errors inside the desktop viewer frame. */

/** What a viewer script error may reveal: kind, vendor script basename and position. */
export interface ViewerScriptError {
  kind: 'SyntaxError' | 'JavaScriptError'
  script: string
  line: number
  column: number
}

const VENDOR_SCRIPT = /\/(?:dist|vendor|core|app)\/([\w.~-]+\.js)$/

/** Never the raw message or URL: either may contain the desktop ticket. */
export function viewerScriptError(event: ErrorEvent): ViewerScriptError {
  let script = '[unknown]'
  try {
    const match = VENDOR_SCRIPT.exec(new URL(event.filename).pathname)
    if (match) script = match[0].slice(1)
  } catch {
    // Inline and blob scripts have no safe vendor pathname.
  }
  return {
    kind: event.error instanceof SyntaxError ? 'SyntaxError' : 'JavaScriptError',
    script,
    line: Number.isFinite(event.lineno) ? event.lineno : 0,
    column: Number.isFinite(event.colno) ? event.colno : 0,
  }
}
