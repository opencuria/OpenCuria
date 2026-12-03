import { describe, expect, it } from 'vitest'
import { desktopPixels, fitDesktopScale } from './desktopScale'

describe('desktopScale', () => {
  it('shrinks to fit, never enlarges and never drops below ten percent', () => {
    const desktop = { width: 1920, height: 1080 }
    expect(fitDesktopScale({ width: 960, height: 1080 }, desktop)).toBe(0.5)
    expect(fitDesktopScale({ width: 4000, height: 4000 }, desktop)).toBe(1)
    expect(fitDesktopScale({ width: 10, height: 10 }, desktop)).toBe(0.1)
    expect(fitDesktopScale({ width: 0, height: 500 }, desktop)).toBe(1)
  })

  it('sizes the frame in CSS pixels', () => {
    expect(desktopPixels({ width: 1280, height: 720 })).toEqual({
      width: '1280px',
      height: '720px',
    })
  })
})
