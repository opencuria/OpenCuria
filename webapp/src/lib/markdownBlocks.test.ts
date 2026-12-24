import { describe, expect, it } from 'vitest'
import { marked } from 'marked'

import { markdownHtmlBlocks } from './markdownBlocks'

const DOCUMENT = `# Title

Some **bold** text with a [link][docs].

- one
- two

  \`\`\`ts
  const inList = true
  \`\`\`

| a | b |
|---|---|
| 1 | 2 |

> quoted

[docs]: https://docs.test/
`

describe('markdownHtmlBlocks', () => {
  it('splits a document at its top-level blocks without changing the HTML', () => {
    const blocks = markdownHtmlBlocks(DOCUMENT)
    expect(blocks.map((html) => /^<(\w+)/.exec(html)?.[1])).toEqual([
      'h1',
      'p',
      'ul',
      'table',
      'blockquote',
    ])
    expect(blocks.join('')).toBe(marked.parse(DOCUMENT, { async: false }))
  })

  it('resolves references defined later in the document', () => {
    expect(markdownHtmlBlocks('See [docs].\n\nMore\n\n[docs]: https://docs.test/')[0]).toContain(
      'href="https://docs.test/"',
    )
  })

  it('keeps raw HTML in one piece, since its elements may span blocks', () => {
    const text = '<details>\n\nHidden *text*\n\n</details>\n\nAfter'
    expect(markdownHtmlBlocks(text)).toEqual([marked.parse(text, { async: false })])
    expect(markdownHtmlBlocks('One <b>two\n\nthree</b>')).toHaveLength(1)
  })

  it('still splits a document that only uses line breaks', () => {
    expect(markdownHtmlBlocks('One<br>two\n\nthree<br/>four')).toHaveLength(2)
  })

  it('has no blocks for an empty document', () => {
    expect(markdownHtmlBlocks('')).toEqual([])
    expect(markdownHtmlBlocks('\n\n')).toEqual([])
  })
})
