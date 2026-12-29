/**
 * Markdown to HTML in top-level blocks, so a growing answer only sanitizes,
 * parses and patches the blocks that changed. The complete document is lexed
 * every time: reference links and open lists or fences stay exact.
 */
import { Parser, Renderer, marked, type Tokens } from 'marked'

const LINE_BREAK = /^<br\s*\/?>$/i

/** Notices raw HTML, whose elements can stay open past the end of their block. */
class BlockRenderer extends Renderer {
  rawHtml = false

  override html(token: Tokens.HTML | Tokens.Tag): string {
    if (!LINE_BREAK.test(token.text.trim())) this.rawHtml = true
    return super.html(token)
  }
}

/** The HTML of each block of `text`; a single one when raw HTML may span blocks. */
export function markdownHtmlBlocks(text: string): string[] {
  const renderer = new BlockRenderer()
  const parser = new Parser({ renderer })
  const blocks = marked
    .lexer(text)
    .map((token) => parser.parse([token]))
    .filter((html) => html !== '')
  return renderer.rawHtml ? [blocks.join('')] : blocks
}
