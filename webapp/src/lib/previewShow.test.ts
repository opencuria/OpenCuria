import { describe, expect, it } from 'vitest'
import { previewShowRequest } from './previewShow'

describe('previewShowRequest', () => {
  it('reads the element of a finished preview_show call', () => {
    expect(
      previewShowRequest({
        state: 'completed',
        display: { preview_show: { process: 'web', selector: '#save', note: 'Here', path: 7 } },
      }),
    ).toEqual({ process: 'web', selector: '#save', text: '', note: 'Here', path: '' })
  })

  it.for([
    { state: 'running', display: { preview_show: { process: 'web' } } },
    { state: 'completed', display: { preview_show: { selector: '#x' } } },
    { state: 'completed', display: { preview_show: 'web' } },
    { state: 'completed' },
  ] as const)('ignores other updates', (delta) => {
    expect(previewShowRequest(delta)).toBeNull()
  })
})
