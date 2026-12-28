import { expect, it, vi } from 'vitest'

import { sanitizeMarkdownHtml } from './markdownHtml'

vi.mock('dompurify', () => ({
  default: () => ({ addHook: vi.fn(), sanitize: () => null }),
}))

it('renders an empty block when the sanitizer cannot return a fragment', () => {
  const fragment = sanitizeMarkdownHtml('<p>Unprocessed text</p>')
  expect(fragment).toBeInstanceOf(DocumentFragment)
  expect(fragment.childNodes).toHaveLength(0)
})
