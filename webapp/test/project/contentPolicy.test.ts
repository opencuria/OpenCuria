// @vitest-environment node
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import { describe, expect, it } from 'vitest'

const webappRoot = resolve(dirname(fileURLToPath(import.meta.url)), '../..')
const read = (file: string) => readFileSync(resolve(webappRoot, file), 'utf8')

/** What nginx sends with every page of the app (the SPA fallback). */
function pageHeaders(): Map<string, string> {
  const location = /location \/ \{([^}]*)\}/.exec(read('nginx.conf'))?.[1] ?? ''
  const headers = location.matchAll(/add_header (\S+) "([^"]*)" always;/g)
  return new Map([...headers].map(([, name = '', value = '']) => [name, value]))
}

describe('content policy of the page', () => {
  const directives = (pageHeaders().get('Content-Security-Policy') ?? '').split('; ')

  it('runs no script but its own files, not even one a chat brings in', () => {
    expect(directives).toEqual(
      expect.arrayContaining(["script-src 'self'", "object-src 'none'", "base-uri 'none'"]),
    )
    // The page itself has none that the policy would block.
    const inline = [...read('index.html').matchAll(/<script\b[^>]*>/g)].filter(
      ([tag]) => !tag.includes(' src="/'),
    )
    expect(inline).toEqual([])
  })

  it('lets no other site frame it: nobody else steers the click that allows an app', () => {
    expect(directives).toContain("frame-ancestors 'none'")
  })
})
