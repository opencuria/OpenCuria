// @vitest-environment node
import { Terminal } from '@xterm/xterm'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { PLAIN_SCREEN } from './terminalScreen'

let terminal: Terminal

/** What a real emulator shows after `output`. */
async function shown(output: string): Promise<string[]> {
  await new Promise<void>((resolve) => {
    terminal.write(output, resolve)
  })
  const { active } = terminal.buffer
  return Array.from({ length: active.length }, (_, row) =>
    (active.getLine(row)?.translateToString(true) ?? '').trimEnd(),
  ).filter((line) => line !== '')
}

describe('PLAIN_SCREEN', () => {
  beforeEach(() => {
    terminal = new Terminal({ cols: 40, rows: 6, allowProposedApi: true })
  })
  afterEach(() => {
    terminal.dispose()
  })

  it('goes on behind the last output', async () => {
    const lines = await shown(`one\r\ntwo\r\nthree${PLAIN_SCREEN}\r\n[ended]`)
    expect(lines).toEqual(['one', 'two', 'three', '[ended]'])
  })

  it('leaves a full-screen program and shows the lines from before it', async () => {
    const program = '\x1b[?1049h\x1b[2J\x1b[H\x1b[?1000h\x1b[?2004hfull screen'
    const lines = await shown(`$ top\r\n${program}${PLAIN_SCREEN}\r\n[ended]`)
    expect(lines).toEqual(['$ top', '[ended]'])
    expect(terminal.modes.mouseTrackingMode).toBe('none')
    expect(terminal.modes.bracketedPasteMode).toBe(false)
  })
})
