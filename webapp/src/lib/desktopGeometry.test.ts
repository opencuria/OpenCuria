import { describe, expect, it } from 'vitest'

import { desktopModalWidthCss } from './desktopGeometry'

describe('desktopGeometry', () => {
  it('caps the desktop modal width by viewport width and aspect-matched height', () => {
    expect(desktopModalWidthCss(1920, 1080)).toBe(
      `min(calc(100vw - 2rem), calc((100dvh - 4.5rem) * ${String(1920 / 1080)}))`,
    )
    expect(desktopModalWidthCss(1024, 768)).toContain(String(1024 / 768))
  })
})
