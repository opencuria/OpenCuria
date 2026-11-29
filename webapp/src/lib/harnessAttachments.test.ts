import { describe, expect, it } from 'vitest'

import type { HarnessPart } from '@opencuria/chat-core/harness'
import { toolAttachments, TOOL_ATTACHMENT_MAX_COUNT } from '@opencuria/chat-core/harnessAttachments'

function makePart(overrides: Partial<HarnessPart> = {}): HarnessPart {
  return {
    id: 'part-1',
    session_id: 'session-1',
    type: 'tool',
    state: 'completed',
    title: '',
    output: '',
    ...overrides,
  }
}

const IMAGE_URL = 'data:image/png;base64,iVBORw0KGgo='
const PDF_URL = 'data:application/pdf;base64,JVBERi0='

describe('toolAttachments', () => {

  it('keeps only file attachments with a mime and a data: URL', () => {
    const part = makePart({
      meta: {
        attachments: [
          { type: 'file', mime: 'image/png', url: IMAGE_URL },
          { type: 'text', mime: 'text/plain', url: 'data:text/plain;base64,aGk=' },
          { type: 'file', mime: '', url: IMAGE_URL },
          { type: 'file', mime: 'image/png', url: 'https://example.com/a.png' },
          { type: 'file', mime: 'application/pdf', url: PDF_URL },
          'broken',
          null,
        ],
      },
    })
    expect(toolAttachments(part)).toEqual([
      { type: 'file', mime: 'image/png', url: IMAGE_URL },
      { type: 'file', mime: 'application/pdf', url: PDF_URL },
    ])
  })

  it('keeps canonical workspace media paths and rejects escapes', () => {
    const path = '/workspace/.opencuria/tool-media/abc.png'
    const part = makePart({
      meta: {
        attachments: [
          { type: 'file', mime: 'image/png', path: '/workspace/../etc/passwd' },
          { type: 'file', mime: 'image/png', path: 'relative.png' },
          { type: 'file', mime: 'image/png', path, filename: 'cat.png', url: IMAGE_URL },
        ],
      },
    })
    expect(toolAttachments(part)).toEqual([
      { type: 'file', mime: 'image/png', path, filename: 'cat.png' },
    ])
  })

  it(`caps the result at ${TOOL_ATTACHMENT_MAX_COUNT} entries like the backend`, () => {
    expect(TOOL_ATTACHMENT_MAX_COUNT).toBe(2)
    const part = makePart({
      meta: {
        attachments: [
          { type: 'file', mime: 'image/png', url: `${IMAGE_URL}1` },
          { type: 'file', mime: 'image/jpeg', url: 'data:image/jpeg;base64,/9j/' },
          { type: 'file', mime: 'application/pdf', url: PDF_URL },
        ],
      },
    })
    const kept = toolAttachments(part)
    expect(kept).toHaveLength(2)
    expect(kept.map((entry) => entry.mime)).toEqual(['image/png', 'image/jpeg'])
  })
})
