import { describe, expect, it } from 'vitest'

import { workspaceAttachmentTokens } from './harnessAttachments'

describe('workspaceAttachmentTokens', () => {
  it('turns each attachment into a labelled file token at its position', () => {
    const attachments = [
      { type: 'image', mime: 'image/png', path: '/workspace/a.png' },
      { type: 'image', mime: 'image/png', path: '/workspace/b.png' },
    ]
    expect(
      workspaceAttachmentTokens(
        attachments,
        (attachment, index) => `${String(index)}:${attachment.path}`,
      ),
    ).toEqual([
      { kind: 'file', path: '/workspace/a.png', label: '0:/workspace/a.png', start: 0, end: 0 },
      { kind: 'file', path: '/workspace/b.png', label: '1:/workspace/b.png', start: 1, end: 1 },
    ])
    expect(workspaceAttachmentTokens([], () => 'x')).toEqual([])
  })
})
