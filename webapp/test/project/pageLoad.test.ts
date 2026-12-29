// @vitest-environment node
import { readdirSync, readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import { describe, expect, it } from 'vitest'

const webappRoot = resolve(dirname(fileURLToPath(import.meta.url)), '../..')
const html = readFileSync(resolve(webappRoot, 'index.html'), 'utf8')

describe('page load', () => {
  it('needs no other server: a page renders offline and behind a firewall', () => {
    const styles = readdirSync(resolve(webappRoot, 'src'), { recursive: true, encoding: 'utf8' })
      .filter((file) => file.endsWith('.css'))
      .map((file) => readFileSync(resolve(webappRoot, 'src', file), 'utf8'))
    expect(styles.length).toBeGreaterThan(0)
    for (const text of [html, ...styles]) expect(text).not.toMatch(/https?:\/\//)
  })

  it('announces the runtime config that startup waits for', () => {
    expect(html).toContain('<link rel="preload" href="/config.json" as="fetch" crossorigin>')
  })
})
