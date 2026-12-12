import { describe, expect, it } from 'vitest'

import { isTrustedDesktopMessage } from './desktopSurfaceRecovery'

describe('desktop surface recovery helpers', () => {
  it('authenticates messages using both iframe source and resolved iframe origin', () => {
    const iframe = document.createElement('iframe')
    iframe.src = 'https://app.example/desktop/viewer?token=secret'
    document.body.append(iframe)
    const source = iframe.contentWindow
    const pageUrl = 'https://app.example/workspaces/1'

    expect(
      isTrustedDesktopMessage({ source, origin: 'https://app.example' }, iframe, pageUrl),
    ).toBe(true)
    expect(
      isTrustedDesktopMessage({ source: window, origin: 'https://app.example' }, iframe, pageUrl),
    ).toBe(false)
    expect(
      isTrustedDesktopMessage({ source, origin: 'https://attacker.example' }, iframe, pageUrl),
    ).toBe(false)
    expect(
      isTrustedDesktopMessage({ source: null, origin: 'https://app.example' }, iframe, pageUrl),
    ).toBe(false)
  })

  it('trusts nothing without a viewer or with a viewer address that is no URL', () => {
    const iframe = document.createElement('iframe')
    iframe.src = 'https://[invalid'
    document.body.append(iframe)
    const message = { source: iframe.contentWindow, origin: 'https://app.example' }

    expect(isTrustedDesktopMessage(message, null, 'https://app.example/')).toBe(false)
    expect(isTrustedDesktopMessage(message, iframe, 'https://app.example/')).toBe(false)
  })
})
