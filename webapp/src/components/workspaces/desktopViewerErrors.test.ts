import { describe, expect, it } from 'vitest'
import { viewerScriptError } from './desktopViewerErrors'

describe('viewerScriptError', () => {
  it('keeps the vendor script basename and position but no ticket', () => {
    const event = new ErrorEvent('error', {
      filename: 'https://desktop.test/vendor/rfb.js?ticket=secret',
      lineno: 12,
      colno: 3,
      error: new SyntaxError('bad token near secret'),
    })
    expect(viewerScriptError(event)).toEqual({
      kind: 'SyntaxError',
      script: 'vendor/rfb.js',
      line: 12,
      column: 3,
    })
  })

  it('reports unknown scripts without a usable URL', () => {
    const report = viewerScriptError(new ErrorEvent('error', { filename: 'blob-inline' }))
    expect(report.script).toBe('[unknown]')
    expect(report.kind).toBe('JavaScriptError')
  })
})
