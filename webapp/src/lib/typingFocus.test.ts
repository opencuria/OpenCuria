import { afterEach, expect, it } from 'vitest'

import { isTypingOutside } from './typingFocus'

afterEach(() => {
  document.body.innerHTML = ''
})

/** A page whose element `focused` has the focus. */
function page(html: string): Element | null {
  document.body.innerHTML = `<div id="host"><textarea id="own"></textarea></div>${html}`
  document.querySelector<HTMLElement>('[data-focus]')?.focus()
  return document.querySelector('#host')
}

it.each([
  ['a field', '<input data-focus />'],
  ['an editor', '<div data-focus tabindex="0" contenteditable="true"></div>'],
  ['an embedded desktop', '<iframe data-focus tabindex="0"></iframe>'],
])('leaves the focus to %s', (_name, html) => {
  expect(isTypingOutside(page(html))).toBe(true)
  expect(isTypingOutside(null)).toBe(true)
})

it.each([
  ['nothing has it', ''],
  ['a button has it', '<button data-focus></button>'],
  ['a read-only block has it', '<div data-focus tabindex="0" contenteditable="false"></div>'],
])('may take the focus while %s', (_name, html) => {
  expect(isTypingOutside(page(html))).toBe(false)
})

it('may move the focus inside of the host', () => {
  const host = page('')
  document.querySelector<HTMLElement>('#own')?.focus()
  expect(isTypingOutside(host)).toBe(false)
})
