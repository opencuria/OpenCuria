import { existsSync, readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import { describe, expect, it } from 'vitest'

const webappRoot = resolve(dirname(fileURLToPath(import.meta.url)), '../../..')
const html = readFileSync(resolve(webappRoot, 'index.html'), 'utf8')

/** Hrefs of the `<link>` tags with the given rel. */
function linkHrefs(rel: string): string[] {
  return [...html.matchAll(/<link\b[^>]*>/g)]
    .map(([tag]) => tag)
    .filter((tag) => tag.includes(`rel="${rel}"`))
    .map((tag) => /href="([^"]+)"/.exec(tag)?.[1] ?? '')
}

describe('favicon assets', () => {
  it('links content-hashed icons so the immutable nginx cache never serves stale ones', () => {
    const svgIcon = linkHrefs('icon').find((href) => href.endsWith('.svg'))
    const [touchIcon] = linkHrefs('apple-touch-icon')

    expect(svgIcon).toBe('/src/assets/brand/favicon.svg')
    expect(touchIcon).toBe('/src/assets/brand/apple-touch-icon.png')
    for (const href of [svgIcon, touchIcon]) {
      expect(existsSync(resolve(webappRoot, `.${href ?? ''}`))).toBe(true)
    }
  })
})
