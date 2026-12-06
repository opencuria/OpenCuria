import { describe, expect, it } from 'vitest'

import { desktopModalWidthCss } from './desktopGeometry'
import { buildDesktopViewerUrl } from '@opencuria/chat-core/desktopSurface'

describe('desktopGeometry', () => {
  it('associates the owning viewer without associating observers', () => {
    const url = new URL(
      buildDesktopViewerUrl('https://ws.test', '/ws/desktop/ws-1/', 'tkt', {
        viewer_client_id: 'client-1',
        intent_revision: 3,
      }),
    )
    // The proxy derives the websocket path, with the same association.
    expect(url.searchParams.get('viewer_client_id')).toBe('client-1')
    expect(url.searchParams.get('intent_revision')).toBe('3')
    expect(url.searchParams.has('path')).toBe(false)
    expect(buildDesktopViewerUrl('', '/ws/desktop/ws-1/', 'tkt')).not.toContain('viewer_client_id')
  })

  it('caps the desktop modal width by viewport width and aspect-matched height', () => {
    expect(desktopModalWidthCss(1920, 1080)).toBe(
      `min(calc(100vw - 2rem), calc((100dvh - 4.5rem) * ${String(1920 / 1080)}))`,
    )
    expect(desktopModalWidthCss(1024, 768)).toContain(`${String(1024 / 768)}`)
  })
})
